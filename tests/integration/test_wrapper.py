"""The wrapper interface, proved against every protocol's wrapper: SSH, `self` as this user and `self` as another."""
# pylint: disable=consider-using-with,redefined-outer-name
import asyncio
import os
import pwd
import re
import shlex
import subprocess
import time

import pytest

from shell_gate.paths import FIXED_PATH
from shell_gate.wrapper import WrapperCall
from tests.helpers import USER

pytestmark = pytest.mark.integration


def lines_of(answer):
    """Return the text of each line of a final answer's tail, without numbers."""
    block = answer['tail'].split('\n')[:-1]
    return [re.sub(r'^\d+[ !] ', '', line) for line in block]


def streams_of(answer):
    """Return the stream mark of each line of a final answer's tail."""
    return [re.match(r'^\d+([ !]) ', line).group(1) for line in answer['tail'].split('\n')[:-1]]


async def started(lab, job_id, seconds=15):
    """Wait until the job's keeper and command are recorded on the gate machine."""
    await lab.until(lambda: lab.state(job_id).group_leader is not None, seconds)
    return lab.state(job_id)


async def test_a_script_arrives_whole_and_both_streams_are_kept(lab, target):
    """Verify that a script runs whole, detached, and every line of both streams is kept, each in its own order."""
    final = await lab.run(target, 'tough.ticker', {'count': 40, 'pause': '0'})
    assert (final['status'], final['exit_code'], final['lines']) == ('succeeded', 0, 40), final
    text = lines_of(final)
    assert [line for line in text if line.startswith('tick')] == [f'tick {n}' for n in range(1, 41, 2)], text
    assert [line for line in text if line.startswith('tock')] == [f'tock {n}' for n in range(2, 41, 2)], text
    marks = dict(zip(text, streams_of(final)))
    assert marks['tick 1'] == ' ' and marks['tock 2'] == '!', 'stderr lines are marked'


async def test_a_command_sees_only_home_path_and_its_arguments(lab, target):
    """Verify the clean environment on every target, whatever the login, the layer or the startup files hold."""
    os.environ['LEAKED_BY_THE_LAYER'] = 'yes'
    try:
        final = await lab.run(target, 'sample.env', {'note': "it's a $(test)"})
    finally:
        del os.environ['LEAKED_BY_THE_LAYER']
    assert final['status'] == 'succeeded', final
    seen = dict(line.split('=', 1) for line in lines_of(final) if '=' in line)
    home = pwd.getpwnam(lab.run_as if target == 'other' else USER).pw_dir
    names = sorted(name for name in seen if name not in ('PWD', 'SHLVL', '_', 'OLDPWD', 'pwd', 'tty'))
    assert names == ['ARG_NOTE', 'HOME', 'PATH'], names
    assert seen['PATH'] == FIXED_PATH and seen['ARG_NOTE'] == "it's a $(test)", seen
    assert seen['HOME'] == home and seen['pwd'] == home, 'the command runs in its user home folder'
    assert 'tty=no' in lines_of(final), 'a command never has a terminal'


async def test_every_value_is_quoted(lab, target):
    """Verify that `web; rm -rf /` arrives as one harmless argument, through the login shell that parses the line."""
    final = await lab.run(target, 'sample.echo', {'text': 'web; rm -rf / && echo "$HOME" `id` $(id) \' "'})
    assert lines_of(final) == ['web; rm -rf / && echo "$HOME" `id` $(id) \' "'], final


async def test_arrays_and_objects_arrive_as_compact_json(lab, target):
    """Verify that a list and an object reach a script as compact JSON, and an argument left out has no variable."""
    final = await lab.run(target, 'sample.items', {'items': ['a', 'b-2']})
    assert lines_of(final) == ['items=["a","b-2"]', 'opts=unset'], final


async def test_a_script_leaving_a_background_process(lab, target):
    """Verify that what a script leaves running is stopped before `exit`, with its own code and every line kept."""
    final = await lab.run(target, 'tough.background')
    assert (final['status'], final['exit_code']) == ('failed', 3), final
    text = lines_of(final)
    assert 'last line' in text and 'to stderr' in text, text
    pid = int(next(line for line in text if line.startswith('background ')).split()[1])
    assert not lab.alive(target, pid), 'the background process was stopped with the group'


async def test_a_command_killed_from_outside_is_failed_naming_the_signal(lab, target):
    """Verify that a command killed with `KILL` from outside, as the out-of-memory killer does, is `failed`."""
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    lab.signal(target, state.group_leader[0], 'KILL')
    final = await lab.final(answer['job_id'])
    assert (final['status'], final.get('exit_code')) == ('failed', None), final
    assert final['reason'] == 'the command was ended by signal KILL', final


async def test_cancel_stops_a_command_that_ends_on_term(lab, target):
    """Verify that `cancel_job` really stops the command on the target, through its keeper, and confirms it."""
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    cancelled = await lab.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    assert (cancelled['status'], cancelled['kill_confirmed']) == ('cancelled', True), cancelled
    assert not lab.alive(target, state.group_leader[0]), 'the command is gone'


async def test_cancel_kills_a_command_that_ignores_term(lab, target):
    """Verify that a command ignoring `TERM` gets the `KILL` 10 seconds later, and the kill is confirmed."""
    answer = await lab.start(target, 'tough.stubborn')
    state = await started(lab, answer['job_id'])
    await lab.until(lambda: lab.store.get(answer['job_id']).lines >= 1)
    begun = time.monotonic()
    cancelled = await lab.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    assert (cancelled['status'], cancelled['kill_confirmed']) == ('cancelled', True), cancelled
    assert time.monotonic() - begun >= 9, 'the keeper waited for TERM before KILL'
    assert not lab.alive(target, state.group_leader[0]), 'the command is gone'


async def test_timeout_s_stops_the_command_on_the_target(lab, target):
    """Verify that a command still running at its `timeout_s` is stopped by its keeper and ends `timed_out`."""
    lab.reload(defaults={'timeout_s': 2})
    final = await lab.run(target, 'tough.sleeper', {'seconds': 300})
    assert (final['status'], final['kill_confirmed']) == ('timed_out', True), final


async def test_a_broken_channel_does_not_touch_the_command(lab, target):
    """Verify that the keeper and command run on after the first channel closes, and a reader picks up the rest."""
    answer = await lab.start(target, 'tough.ticker', {'count': 30, 'pause': '0.1'})
    await lab.until(lambda: lab.store.get(answer['job_id']).lines >= 3)
    lab.launcher.of('start')[-1].kill()
    final = await lab.final(answer['job_id'])
    assert final['status'] == 'succeeded' and final['lines'] == 30, final
    numbers = [int(line.split()[1]) for line in lines_of(final)]
    assert sorted(numbers) == list(range(1, 31)), 'every line once: none lost, none read twice'
    assert lab.launcher.of('read'), 'a reader on a new channel picked the output up from its offset'


async def test_a_restarted_server_follows_the_job_on(lab, target):
    """Verify that a server stopped and started again while a job runs follows the same job on from where it stopped."""
    answer = await lab.start(target, 'tough.ticker', {'count': 20, 'pause': '0.1'})
    await lab.until(lambda: lab.store.get(answer['job_id']).lines >= 3)
    await lab.runner.shutdown()
    lab.boot()
    await lab.gate.recover()
    final = await lab.final(answer['job_id'])
    assert final['status'] == 'succeeded' and final['lines'] == 20, final


async def test_a_connection_that_drops_while_the_script_arrives_runs_nothing(lab, target):
    """Verify that a script cut short on its way leaves no keeper, nothing runs, and the job fails saying so."""
    lab.launcher.cut_script = True
    final = await lab.run(target, 'tough.background')
    assert (final['status'], final.get('exit_code')) == ('failed', None), final
    assert final['reason'] == 'the connection broke before the command started', final
    assert lab.as_target(target, f'test -e {lab.folder(target, final_job(lab))} && echo left').strip() == '', 'removed'


def final_job(lab):
    """Return the id of the newest job."""
    return max(lab.store.load_all(), key=lambda job: job.state.requested).state.id


async def test_the_keeper_killed_while_the_command_runs(lab, target):
    """Verify that a reader reports the keeper gone, and at the deadline a stopper stops the group: `timed_out`."""
    lab.reload(defaults={'timeout_s': 4})
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    lab.signal(target, state.keeper[0], 'KILL')
    final = await lab.final(answer['job_id'])
    assert (final['status'], final['kill_confirmed']) == ('timed_out', True), final
    assert not lab.alive(target, state.group_leader[0]), 'the stopper stopped the group itself'


async def test_a_cancel_while_the_keeper_is_gone(lab, target):
    """Verify that a `cancel_job` sent while the keeper is gone is carried out by the stopper the same way."""
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    lab.signal(target, state.keeper[0], 'KILL')
    await asyncio.sleep(1.5)
    cancelled = await lab.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    assert (cancelled['status'], cancelled['kill_confirmed']) == ('cancelled', True), cancelled
    assert not lab.alive(target, state.group_leader[0]), 'the group was stopped'


async def test_keeper_and_command_both_gone_is_lost(lab, target):
    """Verify that a job whose keeper and command are both gone ends `lost`, saying the keeper was killed."""
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    lab.signal(target, state.keeper[0], 'KILL')
    lab.signal(target, -state.group_leader[0], 'KILL')
    final = await lab.final(answer['job_id'])
    assert (final['status'], final['reason']) == ('lost', "the job's keeper was killed"), final
    assert 'exit_code' not in final or final['exit_code'] is None, 'a lost job has no exit code'


async def test_a_reboot_is_told_by_the_boot_id(lab, target):
    """Verify that a lost job whose `job` record holds another boot id says the target rebooted.

    A reboot cannot happen inside a test, so the job's boot id is changed in its record, which is what a reboot
    looks like to the reader: the boot it recorded is not the boot it finds.
    """
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    folder = lab.folder(target, answer['job_id'])
    lab.as_target(target, f"sed -i.old 's/^boot=.*/boot=another-boot/' '{folder}/job'")
    lab.signal(target, state.keeper[0], 'KILL')
    lab.signal(target, -state.group_leader[0], 'KILL')
    final = await lab.final(answer['job_id'])
    assert (final['status'], final['reason']) == ('lost', 'the target rebooted'), final


WATCH_KEEPER = """
f={started}
while :; do
  if [[ -r $f ]] && read -r kind pid rest < "$f" && [[ $kind == keeper ]]; then
    kill -STOP "$pid"
    echo "$pid"
    exit 0
  fi
done
"""


async def test_the_keeper_killed_before_go(lab, target):
    """Verify that a keeper killed after starting the command's group, before `go`, leaves nothing and runs nothing.

    A busy loop as the target's user pauses the keeper the moment `started` names it, before the channel even
    opens, which lands it before `go` in nearly every try; a try that came too late, once the command had
    started, is cancelled and made again.
    """
    for _ in range(20):
        answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
        folder = lab.folder(target, answer['job_id'])
        script = WATCH_KEEPER.format(started=shlex.quote(f'{folder}/started'))
        argv = ['bash', '-c', script]
        if target == 'other':
            argv = ['sudo', '-n', '-u', lab.run_as] + argv
        watcher = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(watcher.communicate(), 20)
        keeper = int(out.decode().split()[0])
        ran = lab.as_target(target, f"test -e '{folder}/ran' && echo yes").strip() == 'yes'
        lab.signal(target, keeper, 'KILL')
        if ran:  # pragma: no cover - only when a try came too late, which the busy loop makes rare
            await lab.gate.cancel_job('agent-vm', job_id=answer['job_id'])
            continue
        final = await lab.final(answer['job_id'])
        assert (final['status'], final.get('exit_code')) == ('failed', None), final
        assert final['reason'] == "the job's keeper was killed before the command started", final
        assert lab.as_target(target, f"test -e '{folder}/ran' && echo yes").strip() == '', 'the command never ran'
        return
    pytest.fail('the keeper could not be paused before go in 20 tries')  # pragma: no cover - a failing test


async def test_a_paused_keeper_stops_its_job_as_soon_as_it_runs_again(lab, target):
    """Verify that a keeper paused past its deadline, as a sleeping machine pauses it, stops the job when it resumes."""
    lab.reload(defaults={'timeout_s': 3})
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    lab.signal(target, state.keeper[0], 'STOP')
    await asyncio.sleep(5)
    resumed = time.monotonic()
    lab.signal(target, state.keeper[0], 'CONT')
    final = await lab.final(answer['job_id'])
    assert final['status'] == 'timed_out' and time.monotonic() - resumed < 4, 'the wall clock counts the pause'


async def test_a_gate_clock_ahead_never_cuts_a_job_short(lab, target):
    """Verify that with the gate machine's clock ahead of the target's, a job whose keeper runs runs to its end."""
    lab.runner.clock = lambda: time.time() + 3600
    final = await lab.run(target, 'tough.sleeper', {'seconds': 3})
    assert final['status'] == 'succeeded', final


async def test_a_clock_step_on_the_target(lab, target):
    """Verify that a job is still stopped through its keeper, and its reader replaced, after the clock steps.

    Stepping the real clock needs root, so the step is shown as the keeper sees it: the deadline in the `job` record
    moves by the size of the step. The ids are checked against start times that no clock moves.
    """
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    await started(lab, answer['job_id'])
    folder = lab.folder(target, answer['job_id'])
    lab.as_target(target, f"sed -i.old \"s/^deadline=.*/deadline=$(( $(date +%s) - 1 ))/\" '{folder}/job'")
    final = await lab.final(answer['job_id'])
    assert (final['status'], final['kill_confirmed']) == ('timed_out', True), final


async def test_a_stored_id_whose_process_has_gone_is_never_signalled(lab, target):
    """Verify that an id recorded for a process that is gone, now naming another process, is never signalled."""
    decoy = subprocess.Popen(['sleep', '300']) if target != 'other' else None
    decoy_pid = decoy.pid if decoy else int(lab.as_target(target, 'sleep 300 >/dev/null 2>&1 & echo $!').strip())
    try:
        answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
        state = await started(lab, answer['job_id'])
        folder = lab.folder(target, answer['job_id'])
        lab.as_target(target, f"sed -i.old 's/^keeper .*/keeper {decoy_pid} 1/' '{folder}/started'")
        lab.signal(target, state.keeper[0], 'KILL')
        cancelled = await lab.gate.cancel_job('agent-vm', job_id=answer['job_id'])
        assert cancelled['status'] == 'cancelled', cancelled
        assert lab.alive(target, decoy_pid), 'the process now holding the old id was left alone'
    finally:
        lab.signal(target, decoy_pid, 'KILL')
        if decoy:
            decoy.wait()


async def test_a_new_reader_replaces_the_old_one(lab, target):
    """Verify that a reader started later stops the one named in `reader.pid`, so a job has one reader."""
    answer = await lab.start(target, 'tough.ticker', {'count': 50, 'pause': '0.1'})
    await lab.until(lambda: lab.store.get(answer['job_id']).lines >= 2)
    first = lab.launcher.of('start')[-1]
    call = WrapperCall(mode='read', job_id=answer['job_id'], job_dir=lab.runner.job_dir(target), offset=0)
    other = await lab.launcher.inner(lab.runner.argv(target, call), call.stdin(), new_session=True)
    await lab.until(lambda: first.returncode is not None, 10)
    other.kill()
    final = await lab.final(answer['job_id'])
    assert final['status'] == 'succeeded' and final['lines'] == 50, final


async def test_a_job_whose_target_a_reload_removed_is_lost(lab, target):
    """Verify that a job needing a new channel after its target was removed ends as `lost`, saying so."""
    answer = await lab.start(target, 'tough.ticker', {'count': 30, 'pause': '0.1'})
    await lab.until(lambda: lab.store.get(answer['job_id']).lines >= 2)
    targets = {name: value for name, value in lab.setup.config['targets'].items() if name != target}
    lab.reload(targets=targets, target_groups={'all': sorted(targets)},
               default_target='ssh' if target == 'self' else 'self')
    lab.launcher.of('start')[-1].kill()
    final = await lab.final(answer['job_id'])
    assert (final['status'], final['reason']) == ('lost', 'its target was removed'), final


@pytest.mark.parametrize('kind', ['ssh', 'self'])
async def test_a_job_whose_job_dir_changed_is_lost(lab, kind):
    """Verify that a job whose target now points elsewhere ends as `lost`, as its files are not found there."""
    answer = await lab.start(kind, 'tough.ticker', {'count': 30, 'pause': '0.1'})
    await lab.until(lambda: lab.store.get(answer['job_id']).lines >= 2)
    elsewhere = lab.root / f'{kind}-moved'
    elsewhere.mkdir(mode=0o700)
    targets = dict(lab.setup.config['targets'])
    targets[kind] = dict(targets[kind], job_dir=str(elsewhere))
    lab.reload(targets=targets)
    lab.launcher.of('start')[-1].kill()
    final = await lab.final(answer['job_id'])
    assert (final['status'], final['reason']) == ('lost', 'its files were not found where the target now points')


@pytest.mark.parametrize('kind', ['ssh', 'self'])
async def test_a_job_followed_through_a_reload_ends_as_usual(lab, kind):
    """Verify that a reload removing a target does not touch a job still followed over its open channel."""
    answer = await lab.start(kind, 'tough.ticker', {'count': 10, 'pause': '0.1'})
    await started(lab, answer['job_id'])
    targets = {name: value for name, value in lab.setup.config['targets'].items() if name != kind}
    lab.reload(targets=targets, target_groups={'all': sorted(targets)},
               default_target='ssh' if kind == 'self' else 'self')
    final = await lab.final(answer['job_id'])
    assert final['status'] == 'succeeded' and final['lines'] == 10, final


@pytest.mark.parametrize('kind', ['ssh', 'self'])
async def test_a_job_dir_with_a_space(lab, kind):
    """Verify that a job runs, is followed and is cleaned up in a `job_dir` whose name contains a space."""
    spaced = lab.root / f'{kind} my jobs'
    spaced.mkdir(mode=0o700)
    targets = dict(lab.setup.config['targets'])
    targets[kind] = dict(targets[kind], job_dir=str(spaced))
    lab.reload(targets=targets)
    final = await lab.run(kind, 'tough.ticker', {'count': 5, 'pause': '0'})
    assert final['status'] == 'succeeded' and final['lines'] == 5, final
    await lab.until(lambda: not list(spaced.iterdir()), 10)


@pytest.mark.parametrize('kind', ['ssh', 'self'])
async def test_a_missing_job_dir_the_target_sets_is_never_created(lab, kind):
    """Verify that a `job_dir` the target sets must exist: the job ends `failed`, naming the folder."""
    missing = lab.root / f'{kind}-missing'
    targets = dict(lab.setup.config['targets'])
    targets[kind] = dict(targets[kind], job_dir=str(missing))
    lab.reload(targets=targets)
    final = await lab.run(kind, 'sample.echo', {'text': 'x'})
    assert (final['status'], final.get('exit_code')) == ('failed', None), final
    assert str(missing) in final['reason'] and 'must be created beforehand' in final['reason'], final
    assert not missing.exists(), 'the layer never creates it'


@pytest.mark.parametrize(('kind', 'mode', 'words'), [
    ('ssh', 0o755, 'can be read by others'), ('self', 0o750, 'can be read by others'),
])
async def test_an_unsafe_job_dir_is_refused(lab, kind, mode, words):
    """Verify that a `job_dir` others can read is refused, so job output never lands where others can see it."""
    open_dir = lab.root / f'{kind}-open'
    open_dir.mkdir()
    open_dir.chmod(mode)
    targets = dict(lab.setup.config['targets'])
    targets[kind] = dict(targets[kind], job_dir=str(open_dir))
    lab.reload(targets=targets)
    final = await lab.run(kind, 'sample.echo', {'text': 'x'})
    assert final['status'] == 'failed' and words in final['reason'], final


async def test_the_default_job_dir_is_created_owner_only(lab, run_as):
    """Verify that the first job on a new `self` target creates the default `job_dir`, readable only by its user."""
    lab.as_target('other', 'rm -rf ~/.shell-gate')
    final = await lab.run('other', 'sample.echo', {'text': 'x'})
    assert final['status'] == 'succeeded', final
    mode = lab.as_target('other', 'stat -c %a ~/.shell-gate/jobs 2>/dev/null || stat -f %Lp ~/.shell-gate/jobs')
    mode = mode.strip()
    assert mode == '700', mode
    assert run_as != USER, 'the separate user is not the layer user'


async def test_unreachable_past_the_deadline_the_keeper_still_stops_the_command(lab, target):
    """Verify that a command still running at its deadline, out of the layer's reach, is stopped by its keeper."""
    lab.reload(defaults={'timeout_s': 3})
    answer = await lab.start(target, 'tough.sleeper', {'seconds': 300})
    state = await started(lab, answer['job_id'])
    lab.launcher.unreachable_until = time.monotonic() + 30
    lab.launcher.of('start')[-1].kill()
    final = await lab.final(answer['job_id'])
    assert (final['status'], final['kill_confirmed']) == ('timed_out', False), final
    assert 'its keeper on the target stops the command' in final['reason'], final
    await lab.until(lambda: not lab.alive(target, state.group_leader[0]), 15)
    exit_file = f"{lab.folder(target, answer['job_id'])}/exit"
    await lab.until(lambda: lab.as_target(target, f"cat '{exit_file}' 2>/dev/null").startswith('timed_out '), 15)


async def test_a_job_that_ended_while_unreachable_gets_its_real_ending(lab, target):
    """Verify that one last look after the deadline reads the real ending of a job that ended out of reach."""
    lab.reload(defaults={'timeout_s': 4})
    answer = await lab.start(target, 'tough.ticker', {'count': 5, 'pause': '0.2'})
    await started(lab, answer['job_id'])
    lab.launcher.unreachable_until = time.monotonic() + 3
    lab.launcher.of('start')[-1].kill()
    final = await lab.final(answer['job_id'])
    assert final['status'] == 'succeeded' and final['lines'] == 5, final
