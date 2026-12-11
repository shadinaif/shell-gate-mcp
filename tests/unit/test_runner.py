"""Tests for following a job through its wrapper, with a fake runner in place of every channel."""
# pylint: disable=redefined-outer-name
import asyncio
import json

import pytest

from shell_gate.paths import FIXED_PATH
from tests.helpers import UNREACHABLE, USER, data, err, events, exit_frame, frame, out, proc, started, write_private
from tests.unit.rigs import Rig

SSH_TARGET = {'protocol': 'ssh', 'description': 'A server.', 'host': '192.0.2.7', 'user': 'shellgate'}


@pytest.fixture
def rig(setup, launcher, clock):
    """Return a runner with a fake runner and a fake clock."""
    return Rig(setup, launcher, clock)


async def test_a_job_runs_to_success(rig):
    """Verify that a job followed over its first channel ends with the state its `exit` record gives."""
    rig.launcher.on('start', proc(started(), data(out('start'), err('warn')), data(out('done')), exit_frame()))
    job = rig.job()
    state = await rig.run(job)
    assert (state.status, state.exit_code, state.kill_confirmed) == ('succeeded', 0, None), state
    assert job.read_lines(1, 10) == [('o', 'start'), ('e', 'warn'), ('o', 'done')], job.read_lines(1, 10)
    assert state.keeper == [4100, '9004100'] and state.group_leader == [4101, '9004101'], 'the started record is kept'
    assert state.boot == 'boot-1' and state.offset == len(out('start') + err('warn') + out('done')), state.offset
    ended = events(rig.setup.storage, 'ended')
    assert ended and ended[-1]['job'] == job.state.id and ended[-1]['status'] == 'succeeded', ended


async def test_the_first_channel_sends_the_script_and_its_arguments(rig):
    """Verify that the first channel carries the `ARG_` variables, the mode and the script on standard input."""
    rig.launcher.on('start', proc(started(), exit_frame()))
    job = rig.job(args={'seconds': 7}, timeout_s=90)
    await rig.run(job)
    call = rig.launcher.of('start')[0]
    assert call.env == {'ARG_SECONDS': '7'}, call.env
    assert call.wrapper_args[:5] == ['start', job.state.id, '', '90', '0'], call.wrapper_args
    script = (rig.setup.paths.commands / 'sample' / 'slow' / 'slow.sh').read_bytes()
    assert call.stdin == f'{len(script)}\n'.encode() + script, call.stdin[:40]


async def test_an_exec_command_fills_its_placeholders(rig):
    """Verify that an `exec` command's elements, filled and quoted, follow the wrapper's own arguments."""
    rig.launcher.on('start', proc(started(), exit_frame()))
    job = rig.job(cmd='sample.echo', args={'text': 'web; rm -rf /'})
    await rig.run(job, 'sample.echo')
    call = rig.launcher.of('start')[0]
    assert call.words[-3:] == ['--', 'echo', 'web; rm -rf /'], call.words[-3:]
    assert call.stdin == b'0\n', call.stdin


async def test_a_self_channel_runs_through_env_in_a_new_session(rig):
    """Verify that a `self` channel starts with `env -i`, HOME and the fixed PATH, in a session of its own."""
    rig.launcher.on('start', proc(started(), exit_frame()))
    await rig.run(rig.job())
    call = rig.launcher.of('start')[0]
    assert call.new_session, 'a self channel starts in a new session, with no terminal'
    assert call.argv[:2] == ['env', '-i'] and f'PATH={FIXED_PATH}' in call.argv, call.argv[:5]


async def test_an_ssh_channel_runs_through_ssh(rig):
    """Verify that a job on an SSH target goes through `ssh` with the command line as its last argument."""
    rig.reload(targets={'here': rig.setup.config['targets']['here'], 'box': SSH_TARGET},
               target_groups={'all': ['here', 'box']})
    rig.launcher.on('start', proc(started(), exit_frame()))
    await rig.run(rig.job(target='box'))
    call = rig.launcher.of('start')[0]
    assert call.argv[0] == 'ssh' and call.argv[-2] == 'shellgate@192.0.2.7', call.argv[-3:]


@pytest.mark.parametrize(('exit_args', 'expected'), [
    ({'code': 3}, ('failed', 3, None, None)),
    ({'code': None, 'signal': 'KILL'}, ('failed', None, 'KILL', None)),
    ({'how': 'timed_out', 'code': None, 'signal': 'TERM'}, ('timed_out', None, 'TERM', True)),
    ({'how': 'timed_out', 'code': None, 'signal': 'KILL', 'kill_confirmed': False}, ('timed_out', None, 'KILL', False)),
])
async def test_the_ending_comes_from_the_exit_record(rig, exit_args, expected):
    """Verify each ending: another code, a signal no stop asked for, and a deadline, with `kill_confirmed`."""
    rig.launcher.on('start', proc(started(), exit_frame(**exit_args)))
    state = await rig.run(rig.job())
    assert (state.status, state.exit_code, state.signal, state.kill_confirmed) == expected, state


async def test_a_signal_is_named_in_the_reason(rig):
    """Verify that a command killed from outside, as the out-of-memory killer does, is `failed` naming the signal."""
    rig.launcher.on('start', proc(started(), exit_frame(code=None, signal='KILL')))
    state = await rig.run(rig.job())
    assert state.reason == 'the command was ended by signal KILL', state.reason


async def test_a_timeout_names_the_limit(rig):
    """Verify that a job stopped at its deadline says which limit was reached."""
    rig.launcher.on('start', proc(started(), exit_frame(how='timed_out', code=None, signal='TERM')))
    assert (await rig.run(rig.job(timeout_s=90))).reason == 'reached its timeout_s of 90 seconds', 'the limit is named'


async def test_the_exit_code_of_ssh_itself_is_never_the_ending(rig):
    """Verify that a channel ending with 255 after an `exit` record of 255 is a command that exited 255."""
    rig.launcher.on('start', proc(started(), exit_frame(code=255), code=255))
    state = await rig.run(rig.job())
    assert (state.status, state.exit_code) == ('failed', 255), state


async def test_a_job_whose_channel_opens_slowly_is_connecting(rig):
    """Verify that a job is `running` with `connecting` until its first channel has started the keeper."""
    rig.launcher.on('start', proc(0.3, started(), exit_frame()))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.1)
    assert (job.state.status, job.state.connecting) == ('running', True), job.state
    await rig.ended(job)
    assert job.state.connecting is False, 'the flag is cleared once the keeper has started'


async def test_a_target_that_cannot_be_reached_fails_before_anything_runs(rig):
    """Verify that a job whose first channel never connects ends as `failed`, with no exit code, in plain words."""
    rig.launcher.on('start', proc(code=255, stderr=UNREACHABLE))
    state = await rig.run(rig.job())
    assert (state.status, state.exit_code) == ('failed', None), state
    assert 'cannot be reached at that address and port' in state.reason and UNREACHABLE in state.reason, state.reason


async def test_a_target_with_no_bash_5_fails_naming_each_bash(rig):
    """Verify that a target with no bash 5 or newer fails before anything runs, naming each bash and how to fix it."""
    rig.launcher.on('start', proc(frame('NOBASH5', '/bin/bash:3.2.57'), code=1))
    state = await rig.run(rig.job())
    assert (state.status, state.exit_code) == ('failed', None), state
    assert '/bin/bash 3.2.57' in state.reason and 'brew install bash' in state.reason, state.reason


async def test_a_job_dir_problem_fails_naming_it(rig):
    """Verify that a refusal by the wrapper, such as a missing `job_dir`, ends the job as `failed` with its words."""
    words = 'job_dir /srv/jobs does not exist; it must be created beforehand'
    rig.launcher.on('start', proc(frame('HELLO'), frame('FAIL', words), code=1))
    state = await rig.run(rig.job())
    assert (state.status, state.reason) == ('failed', words), state


async def test_a_broken_channel_is_followed_again_from_its_offset(rig):
    """Verify that after a broken channel, the layer reconnects every 30 seconds and reads on from its byte offset."""
    first = data(out('one'))
    rig.launcher.on('start', proc(started(), first, code=255, stderr='Connection to 192.0.2.7 closed by remote host.'))
    rig.launcher.on('read', proc(code=255, stderr=UNREACHABLE), proc(code=255, stderr=UNREACHABLE),
                    proc(data(out('two')), exit_frame()))
    job = rig.job(timeout_s=600)
    start = rig.clock.now
    state = await rig.run(job)
    assert state.status == 'succeeded', state
    reads = rig.launcher.of('read')
    assert len(reads) == 3 and all(call.wrapper_args[4] == str(len(out('one'))) for call in reads), 'from the offset'
    assert rig.clock.now - start == pytest.approx(60), 'one try at once, then every 30 seconds'
    assert job.read_lines(1, 5) == [('o', 'one'), ('o', 'two')], 'no line is lost or read twice'


async def test_a_job_shows_reconnecting_while_its_channel_is_broken(rig):
    """Verify that a job whose channel broke is still `running`, with `reconnecting` set, until a channel works."""
    rig.launcher.on('start', proc(started(), code=255))
    rig.launcher.on('read', proc(0.3, exit_frame()))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.15)
    assert (job.state.status, job.state.reconnecting) == ('running', True), job.state
    await rig.ended(job)
    assert job.state.reconnecting is False, 'the flag is cleared once the job is followed again'


async def test_unreachable_at_the_deadline_ends_timed_out_unconfirmed(rig):
    """Verify that a target still out of reach at the last look ends the job as `timed_out`, `kill_confirmed: false`."""
    rig.launcher.on('start', proc(started(), code=255))
    job = rig.job(timeout_s=60)
    state = await rig.run(job)
    assert (state.status, state.kill_confirmed) == ('timed_out', False), state
    assert 'its keeper on the target stops the command' in state.reason and UNREACHABLE in state.reason, state.reason
    assert len(rig.launcher.of('read')) == 3, 'at once, after 30 s, then the last look at the deadline'


async def test_unreachable_before_the_started_record_says_what_is_unknown(rig):
    """Verify that when no `started` record ever arrived, the reason says only what is known, never naming a keeper."""
    rig.launcher.on('start', proc(frame('HELLO'), code=255))
    state = await rig.run(rig.job(timeout_s=30))
    assert (state.status, state.kill_confirmed) == ('timed_out', False), state
    assert state.reason.startswith('the target could not be reached; whether the command started is unknown, and if '
                                   'it did, its keeper stops it at the deadline'), state.reason


@pytest.mark.parametrize(('frames', 'expected'), [
    ([exit_frame(how='timed_out', code=None, signal='TERM')], ('timed_out', True, '')),
    ([exit_frame(code=0)], ('succeeded', None, '')),
    ([frame('GONE', '1', '0', 'changed')], ('lost', None, 'the target rebooted')),
    ([frame('GONE', '1', '0', 'same')], ('lost', None, "the job's keeper was killed")),
    ([frame('GONE', '0', '0', 'same')], ('failed', None, "the job's keeper was killed before the command started")),
    ([frame('NOKEEPER')], ('failed', None, 'the connection broke before the command started')),
    ([frame('MISSING')], ('lost', None, 'its files were not found where the target now points')),
])
async def test_one_last_look_decides(rig, frames, expected):
    """Verify each ending the last look can find: a real `exit`, a reboot, a killed keeper and a job that never ran."""
    rig.launcher.on('start', proc(started(), code=255))
    rig.launcher.on('read', proc(code=255, stderr=UNREACHABLE), proc(code=255, stderr=UNREACHABLE),
                    proc(*frames))
    state = await rig.run(rig.job(timeout_s=60))
    status, kill_confirmed, reason = expected
    assert (state.status, state.kill_confirmed) == (status, kill_confirmed), state
    if reason:
        assert state.reason == reason, state.reason


async def test_a_lost_or_failed_job_has_no_exit_code(rig):
    """Verify that a job whose outcome is unknown is never reported with an exit code."""
    rig.launcher.on('start', proc(started(), frame('GONE', '1', '0', 'same')))
    state = await rig.run(rig.job())
    assert (state.status, state.exit_code) == ('lost', None), state


async def test_a_keeper_still_running_at_the_last_look_is_followed_on(rig):
    """Verify that a keeper still running past the gate machine's deadline is followed, never cut short."""
    rig.launcher.on('start', proc(started(), code=255))
    rig.launcher.on('read', proc(code=255, stderr=UNREACHABLE), proc(code=255, stderr=UNREACHABLE),
                    proc(data(out('still going')), exit_frame()))
    state = await rig.run(rig.job(timeout_s=60))
    assert state.status == 'succeeded', state


async def test_a_command_whose_keeper_is_gone_is_stopped_at_the_deadline(rig):
    """Verify that a reader reporting the keeper gone, the command alive, gets the group stopped at the deadline."""
    rig.launcher.on('start', proc(started(), frame('GONE', '1', '1', 'same')))
    rig.launcher.on('stop', proc(frame('STOP', 'group', '1')))
    job = rig.job(timeout_s=120)
    start = rig.clock.now
    state = await rig.run(job)
    assert (state.status, state.kill_confirmed) == ('timed_out', True), state
    assert rig.clock.now - start >= 120, 'nothing is stopped before the deadline by the gate machine clock'
    assert rig.launcher.of('stop'), 'a stopper stops the group itself'


async def test_a_job_resumes_after_a_restart(rig):
    """Verify that a running job found at startup is followed again from where it stopped."""
    job = rig.job(started=rig.clock.now, offset=9, keeper=[4100, '9004100'], group_leader=[4101, '9004101'],
                  boot='boot-1')
    job.append_lines([('o', 'one')])
    job.save()
    rig.launcher.on('read', proc(data(out('two')), exit_frame()))
    rig.runner.resume(job)
    await rig.ended(job)
    assert rig.launcher.of('read')[0].wrapper_args[4] == '9', 'the reader starts from the saved offset'
    assert job.read_lines(1, 5) == [('o', 'one'), ('o', 'two')], job.read_lines(1, 5)


async def test_a_job_whose_target_was_removed_is_lost(rig):
    """Verify that a job needing a new channel to a target a reload removed ends as `lost`, saying so."""
    rig.launcher.on('start', proc(started(), code=255))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0)
    rig.reload(targets={'other': {'protocol': 'self', 'description': 'x', 'run_as': USER}},
               target_groups={'all': ['other']}, default_target='other')
    await rig.ended(job)
    assert (job.state.status, job.state.reason) == ('lost', 'its target was removed'), job.state


async def test_a_job_followed_over_its_open_channel_ends_as_usual_through_a_reload(rig):
    """Verify that a reload removing a target does not touch a job still followed over its open channel."""
    rig.launcher.on('start', proc(started(), 0.2, data(out('x')), exit_frame()))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    rig.reload(targets={'other': {'protocol': 'self', 'description': 'x', 'run_as': USER}},
               target_groups={'all': ['other']}, default_target='other')
    await rig.ended(job)
    assert job.state.status == 'succeeded', job.state


async def test_the_job_folder_on_the_target_is_removed_once_read(rig):
    """Verify that the layer cleans the job's folder up on its target once it has read the `exit` record."""
    rig.launcher.on('start', proc(started(), exit_frame()))
    rig.launcher.on('clean', proc(frame('CLEANED')))
    job = rig.job()
    await rig.run(job)
    await asyncio.sleep(0.05)
    cleans = rig.launcher.of('clean')
    assert len(cleans) == 1 and cleans[0].wrapper_args[1] == job.state.id, cleans
    assert not rig.store.get(job.state.id).state.left_on_target, 'nothing is left on the target'


async def test_a_lost_job_folder_is_removed_the_next_time_the_target_is_reached(rig):
    """Verify that a folder left behind by a lost job is cleaned up once a later job reaches the same target."""
    rig.launcher.on('start', proc(started(), frame('GONE', '1', '0', 'same')))
    lost = rig.job()
    await rig.run(lost)
    assert rig.store.get(lost.state.id).state.left_on_target, 'the lost job left its folder on the target'
    rig.launcher.on('start', proc(started(keeper=5100, group=5101), exit_frame()))
    rig.launcher.on('clean', proc(frame('CLEANED')), proc(frame('CLEANED')))
    await rig.run(rig.job())
    await asyncio.sleep(0.05)
    cleaned = [call.wrapper_args[1] for call in rig.launcher.of('clean')]
    assert lost.state.id in cleaned, cleaned
    assert not rig.store.get(lost.state.id).state.left_on_target, 'the mark is cleared once cleaned'


async def test_a_busy_folder_is_kept_for_a_later_try(rig):
    """Verify that a folder whose keeper or group is still alive is not removed, and stays marked."""
    rig.launcher.on('start', proc(started(), frame('GONE', '1', '0', 'same')))
    lost = rig.job()
    await rig.run(lost)
    rig.launcher.on('start', proc(started(keeper=5100, group=5101), exit_frame()))
    rig.launcher.on('clean', proc(frame('BUSY')), proc(frame('CLEANED')))
    await rig.run(rig.job())
    await asyncio.sleep(0.05)
    assert rig.store.get(lost.state.id).state.left_on_target, 'a busy folder stays marked for later'


async def test_cancel_stops_through_the_keeper(rig):
    """Verify that a stop is recorded first, then sent through a stopper, and the job ends `cancelled`, confirmed."""
    rig.launcher.on('start', proc(started(), data(out('working')), hang=True))
    recorded = []

    def stopper():
        recorded.append(rig.store.get(job.state.id).state.stopping)
        return proc(exit_frame(how='stopped', code=None, signal='TERM'), frame('STOP', 'keeper', '1'))()

    rig.launcher.on('stop', stopper)
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.stop(job, 'cancelled by the agent')
    assert recorded == ['cancelled by the agent'], 'the stop is recorded on disk before the stopper is sent'
    assert (job.state.status, job.state.kill_confirmed, job.state.reason) == (
        'cancelled', True, 'cancelled by the agent'), job.state
    assert rig.launcher.of('stop')[0].wrapper_args[5] == 'cancelled by the agent', 'the reason goes to the stop file'


async def test_a_stop_recorded_before_the_end_gives_cancelled_whatever_exit_says(rig):
    """Verify that a job whose stop was recorded ends `cancelled`, even when `exit` says it timed out."""
    rig.launcher.on('start', proc(started(), hang=True))
    rig.launcher.on('stop', proc(exit_frame(how='timed_out', code=None, signal='TERM'), frame('STOP', 'keeper', '1')))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.stop(job, 'cancelled on the gate machine')
    assert job.state.status == 'cancelled', job.state


async def test_a_stop_the_stopper_could_not_confirm(rig):
    """Verify that a stop with no `exit` within the stopper's wait ends `cancelled` with `kill_confirmed: false`."""
    rig.launcher.on('start', proc(started(), hang=True))
    rig.launcher.on('stop', proc(frame('STOP', 'timeout', '0')))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.stop(job, 'cancelled by the agent')
    assert (job.state.status, job.state.kill_confirmed) == ('cancelled', False), job.state
    assert 'no exit record within 15 seconds' in job.state.reason, job.state.reason


async def test_a_stop_whose_second_channel_fails(rig):
    """Verify that a stopper that cannot reach the target leaves `kill_confirmed: false` with SSH's reason."""
    rig.launcher.on('start', proc(started(), hang=True))
    rig.launcher.on('stop', proc(code=255, stderr=UNREACHABLE))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.stop(job, 'cancelled by the agent')
    assert (job.state.status, job.state.kill_confirmed) == ('cancelled', False), job.state
    assert UNREACHABLE in job.state.reason, job.state.reason


async def test_a_stop_while_the_keeper_is_gone_stops_the_group(rig):
    """Verify that a cancel sent while the keeper is gone, before the deadline, is carried out by the stopper.

    The fake clock ends the wait for the deadline at once, so the cancel is sent as the job starts, before the
    reader's report that the keeper is gone has been handled.
    """
    rig.launcher.on('start', proc(started(), frame('GONE', '1', '1', 'same')))
    rig.launcher.on('stop', proc(frame('STOP', 'group', '1')))
    job = rig.job(timeout_s=3600)
    rig.runner.start(job, rig.command())
    await rig.runner.stop(job, 'cancelled by the agent')
    assert (job.state.status, job.state.kill_confirmed) == ('cancelled', True), job.state


async def test_the_ended_event_of_an_unknown_job_can_still_be_awaited(rig):
    """Verify that waiting for a job that has already ended returns at once."""
    rig.launcher.on('start', proc(started(), exit_frame()))
    job = rig.job()
    await rig.run(job)
    await asyncio.wait_for(rig.runner.ended(job.state.id).wait(), 0.5)


async def test_shutdown_leaves_running_jobs_running(rig):
    """Verify that stopping the server closes its channels but never ends a job: the next start follows it."""
    rig.launcher.on('start', proc(started(), hang=True))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.shutdown()
    again = rig.store.get(job.state.id).state
    assert again.status == 'running', again
    saved = json.loads((job.folder / 'state.json').read_text())
    assert saved['keeper'] == [4100, '9004100'], 'what the next start needs is on disk'


async def test_output_moves_last_output(rig):
    """Verify that each piece of output updates when the job last printed, by the gate machine's clock."""
    rig.launcher.on('start', proc(started(), data(out('x')), exit_frame()))
    job = rig.job()
    await rig.run(job)
    assert job.state.last_output == rig.clock.now, job.state.last_output


async def test_a_job_on_an_ssh_target_records_its_key_options(rig):
    """Verify that a key file is never read by the runner: it only names it, and SSH reads it."""
    rig.reload(targets={'here': rig.setup.config['targets']['here'], 'box': SSH_TARGET},
               target_groups={'all': ['here', 'box']})
    write_private(rig.setup.paths.target_key('box'), 'not a real key')
    rig.launcher.on('start', proc(started(), exit_frame()))
    await rig.run(rig.job(target='box'))
    assert str(rig.setup.paths.target_key('box')) in rig.launcher.of('start')[0].argv, 'the key path is given to ssh'


async def test_a_job_found_stopping_at_startup_is_stopped_again(rig):
    """Verify that a job whose stop was recorded before a restart is stopped again when it is followed on."""
    job = rig.job(started=rig.clock.now, keeper=[4100, '9004100'], stopping='cancelled by the agent')
    rig.launcher.on('read', proc(started(), hang=True))
    rig.launcher.on('stop', proc(exit_frame(how='stopped', code=None, signal='TERM'), frame('STOP', 'keeper', '1')))
    rig.runner.resume(job)
    await rig.ended(job)
    assert (job.state.status, job.state.reason) == ('cancelled', 'cancelled by the agent'), job.state
    assert len(rig.launcher.of('stop')) == 1, 'the stop is sent again'


async def test_a_fault_in_the_layer_while_following_fails_the_job_saying_so(rig):
    """Verify that an unexpected error while following a job ends it `failed`, naming the error, never stuck."""
    def broken():
        raise RuntimeError('the fake runner broke')

    rig.launcher.on('start', broken)
    state = await rig.run(rig.job())
    assert (state.status, state.reason) == ('failed', 'the layer could not follow the job: the fake runner broke')


async def test_a_channel_the_system_cannot_open_fails_the_job(rig):
    """Verify that a first channel the system refuses to start, such as with no file handles left, fails the job."""
    def refused():
        raise OSError(24, 'Too many open files')

    rig.launcher.on('start', refused)
    state = await rig.run(rig.job())
    assert state.status == 'failed', state
    assert state.reason == 'the channel could not be opened: [Errno 24] Too many open files', state.reason


async def test_a_keeper_reported_gone_after_the_deadline_is_stopped_at_once(rig):
    """Verify that a keeper reported gone past the deadline gets its group stopped with no wait, saying if it failed."""
    rig.launcher.on('start', proc(started(), frame('GONE', '1', '1', 'same')))
    rig.launcher.on('stop', proc(frame('STOP', 'group', '0')))
    job = rig.job(timeout_s=60, started=rig.clock.now - 100)
    start = rig.clock.now
    state = await rig.run(job)
    assert rig.clock.now == start, 'nothing waits once the deadline has passed'
    assert (state.status, state.kill_confirmed) == ('timed_out', False), state
    assert state.reason == ("reached its timeout_s of 60 seconds; the command may still be running: the command's "
                            'group did not end'), state.reason


async def test_a_cancel_during_the_deadline_stop_decides_the_ending(rig):
    """Verify that a cancel finishing while the deadline's stopper still runs decides the ending, and stays."""
    rig.launcher.on('start', proc(started(), frame('GONE', '1', '1', 'same')))
    rig.launcher.on('stop', proc(0.2, frame('STOP', 'group', '1')),
                    proc(exit_frame(how='stopped', code=None, signal='TERM'), frame('STOP', 'keeper', '1')))
    job = rig.job(timeout_s=60, started=rig.clock.now - 100)
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.stop(job, 'cancelled by the agent')
    await asyncio.sleep(0.3)
    assert (job.state.status, job.state.reason) == ('cancelled', 'cancelled by the agent'), job.state
    assert len(rig.launcher.of('stop')) == 2, 'both stoppers ran'


async def test_a_job_that_ends_while_the_layer_waits_to_reconnect_is_left_ended(rig):
    """Verify that a job ended by a stop during the wait between tries is not reconnected to."""
    stopped = asyncio.Event()

    async def wait_for_the_stop(_seconds):
        await stopped.wait()

    rig.runner.sleep = wait_for_the_stop
    rig.launcher.on('start', proc(started(), code=255))
    rig.launcher.on('read', proc(code=255, stderr=UNREACHABLE))
    rig.launcher.on('stop', proc(exit_frame(how='stopped', code=None, signal='TERM'), frame('STOP', 'keeper', '1')))
    job = rig.job(timeout_s=600)
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.stop(job, 'cancelled by the agent')
    stopped.set()
    await asyncio.sleep(0.05)
    assert job.state.status == 'cancelled', job.state
    assert len(rig.launcher.of('read')) == 1, 'no reader is opened once the job has ended'


async def test_a_reader_that_breaks_again_is_followed_by_another(rig):
    """Verify that a reader breaking after it reached the target is replaced by another 30 seconds later."""
    rig.launcher.on('start', proc(started(), code=255))
    rig.launcher.on('read', proc(frame('HELLO'), data(out('one')), code=255),
                    proc(frame('HELLO'), data(out('two')), exit_frame()))
    job = rig.job(timeout_s=600)
    start = rig.clock.now
    state = await rig.run(job)
    assert state.status == 'succeeded' and rig.clock.now - start == 30, 'the next reader comes after the usual wait'
    assert job.read_lines(1, 5) == [('o', 'one'), ('o', 'two')], job.read_lines(1, 5)


async def test_frames_after_the_job_ended_are_not_read(rig):
    """Verify that a channel opening as its job ends, such as on a cancel at that moment, adds nothing to the job."""
    job = rig.job()

    def opened_as_the_job_ends():
        rig.runner.finish(job, 'cancelled', reason='cancelled on the gate machine')
        return proc(started(), data(out('too late')), exit_frame())()

    rig.launcher.on('start', opened_as_the_job_ends)
    state = await rig.run(job)
    assert (state.status, state.reason) == ('cancelled', 'cancelled on the gate machine'), state
    assert job.lines == 0 and state.keeper is None, 'nothing from the channel was taken'


async def test_frames_the_layer_does_not_know_are_skipped(rig):
    """Verify that a frame of a kind the reader does not act on, such as `BUSY`, is skipped and the job carries on."""
    rig.launcher.on('start', proc(started(), frame('BUSY'), data(out('fine')), exit_frame()))
    job = rig.job()
    state = await rig.run(job)
    assert state.status == 'succeeded' and job.read_lines(1, 5) == [('o', 'fine')], state


async def test_a_job_ends_once(rig):
    """Verify that a job already ended keeps its first ending, and is logged once."""
    rig.launcher.on('start', proc(started(), exit_frame()))
    job = rig.job()
    await rig.run(job)
    rig.runner.finish(job, 'failed', reason='a late report')
    assert job.state.status == 'succeeded', job.state
    assert len([line for line in events(rig.setup.storage, 'ended') if line['job'] == job.state.id]) == 1


async def test_a_stop_on_a_target_since_removed_cannot_be_confirmed(rig):
    """Verify that a cancel of a job whose target a reload removed ends it `cancelled`, saying it may still run."""
    rig.launcher.on('start', proc(started(), hang=True))
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    rig.reload(targets={'other': {'protocol': 'self', 'description': 'x', 'run_as': USER}},
               target_groups={'all': ['other']}, default_target='other')
    await rig.runner.stop(job, 'cancelled by the agent')
    assert (job.state.status, job.state.kill_confirmed) == ('cancelled', False), job.state
    assert job.state.reason == ('cancelled by the agent; the command may still be running: its target was '
                                'removed'), job.state.reason
    assert rig.launcher.of('stop') == [], 'no stopper is sent to a target no longer configured'


async def test_a_stop_whose_channel_cannot_open_cannot_be_confirmed(rig):
    """Verify that a stopper the system cannot start ends the job `cancelled` unconfirmed, with the system's reason."""
    def refused():
        raise OSError(24, 'Too many open files')

    rig.launcher.on('start', proc(started(), hang=True))
    rig.launcher.on('stop', refused)
    job = rig.job()
    rig.runner.start(job, rig.command())
    await asyncio.sleep(0.05)
    await rig.runner.stop(job, 'cancelled by the agent')
    assert (job.state.status, job.state.kill_confirmed) == ('cancelled', False), job.state
    assert job.state.reason.endswith('the second channel could not be opened: [Errno 24] Too many open files')


async def test_stopping_a_job_that_is_not_running_does_nothing(rig):
    """Verify that a stop of a job that already ended sends no stopper and keeps its ending."""
    rig.launcher.on('start', proc(started(), exit_frame()))
    job = rig.job()
    await rig.run(job)
    await rig.runner.stop(job, 'cancelled by the agent')
    assert job.state.status == 'succeeded' and job.state.stopping is None, job.state
    assert rig.launcher.of('stop') == [], 'no stopper is sent'


async def test_a_fault_after_the_job_ended_leaves_its_ending(rig):
    """Verify that an unexpected error while following a job that has already ended keeps the ending it had."""
    job = rig.job()

    def ends_then_breaks():
        rig.runner.finish(job, 'cancelled', reason='cancelled on the gate machine')
        raise RuntimeError('the fake runner broke')

    rig.launcher.on('start', ends_then_breaks)
    state = await rig.run(job)
    assert (state.status, state.reason) == ('cancelled', 'cancelled on the gate machine'), state
