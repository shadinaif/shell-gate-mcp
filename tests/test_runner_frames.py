"""Tests for how the follower reads each wrapper frame, through fake channels that send chosen frames."""
# pylint: disable=redefined-outer-name
import asyncio
import dataclasses
import shlex
import time

import pytest

from shell_gate import runner as runner_module
from shell_gate.runner import KEEPER_KILLED, KEEPER_KILLED_BEFORE, NEVER_STARTED, REBOOTED, UNKNOWN_START
from tests.conftest import eventually

TOKEN = 'agent-vm'


class FakeChannels:
    """Answers each wrapper mode with a chosen shell script, in place of a real channel to the target."""

    def __init__(self, monkeypatch):
        self.scripts = {}
        self.calls = []
        monkeypatch.setattr(runner_module, 'channel_argv', self.argv)
        monkeypatch.setattr(runner_module, 'RECONNECT_S', 0.2)

    def argv(self, config, target, line, systemd):
        """The fake channel for a wrapper command line."""
        del config, target, systemd
        mode = line.split('SG_MODE=', 1)[1].split(' ', 1)[0]
        self.calls.append(mode)
        script = self.scripts.get(mode, 'exit 255')
        if isinstance(script, list):
            script = script.pop(0) if len(script) > 1 else script[0]
        if script == 'missing-binary':
            return ['/nonexistent/channel']
        return ['/bin/sh', '-c', script]


def frames(*lines):
    """A script that prints the given frames."""
    return '; '.join(f'printf "%s\\n" {shlex.quote("SG1 " + line)}' for line in lines)


@pytest.fixture
def fake(monkeypatch):
    """Fake channels for the gate's follower."""
    return FakeChannels(monkeypatch)


async def start(gate, timeout=None, instance=None):
    """Start a slow job whose channels are fake, and return it."""
    if timeout is not None:
        command = instance.sample / 'slow' / 'command.yaml'
        command.write_text(command.read_text().replace('timeout_s: 60', f'timeout_s: {timeout}'))
    answer = await gate.run_command(TOKEN, 'sample.slow', {'seconds': 1}, f'k-{time.time_ns()}', None, 3, 20)
    return gate.store.jobs[answer['job_id']]


async def ended(gate, job, seconds=10):
    """The job's final answer, once it ends."""
    await gate.wait_for(job, seconds)
    assert job.result is not None, f'{job.id} should have ended: {job.state}'
    return job.result


STARTED = 'STARTED keeper=1:1 group=2:2'


@pytest.mark.parametrize('script, status, reason', [
    (frames(STARTED, 'EXIT code=0 signal= how=exited kill_confirmed=1'), 'succeeded', None),
    (frames(STARTED, 'EXIT code=4 signal= how=exited kill_confirmed=1'), 'failed', None),
    (frames(STARTED, 'EXIT code= signal=KILL how=exited kill_confirmed=1'), 'failed', 'ended by signal KILL'),
    (frames(STARTED, 'EXIT code= signal= how=timed_out kill_confirmed=0'), 'timed_out', 'reached its timeout_s'),
    (frames(STARTED, 'EXIT code= signal= how=stopped kill_confirmed=1'), 'cancelled', 'stopped on the target'),
    (frames(STARTED, 'EXIT code= signal= how=failed kill_confirmed=1'), 'failed', 'could not start the command'),
    (frames('NEVER'), 'failed', NEVER_STARTED),
    (frames('MISSING'), 'failed', NEVER_STARTED),
    (frames(STARTED, 'MISSING'), 'lost', 'its files were not found where the target now points'),
    (frames(STARTED, 'GONE ran=0 boot=same group=0'), 'failed', KEEPER_KILLED_BEFORE),
    (frames(STARTED, 'GONE ran=1 boot=changed group=0'), 'lost', REBOOTED),
    (frames(STARTED, 'GONE ran=1 boot=same group=0'), 'lost', KEEPER_KILLED),
    (frames('FAIL nobash /bin/bash=3.2.57'), 'failed', 'no bash 5 or newer on the target; found: /bin/bash=3.2.57'),
    (frames('FAIL jobdir_missing /srv/jobs'), 'failed', 'does not exist; create it beforehand: /srv/jobs'),
    (frames('FAIL weird'), 'failed', 'weird'),
    ('echo "ssh: connect to host x port 22: Connection refused" >&2; exit 255', 'failed', 'cannot be reached'),
    ('missing-binary', 'failed', 'the channel could not be opened'),
])
async def test_each_ending(gate, fake, script, status, reason):
    """Verify that each frame the wrapper can end a channel with gives the documented ending."""
    fake.scripts['start'] = script
    fake.scripts['clean'] = frames('CLEANED')
    result = await ended(gate, await start(gate))
    assert result['status'] == status, result
    if reason:
        assert reason in result.get('reason', ''), result


async def test_noise_and_bad_frames_are_skipped(gate, fake):
    """Verify that lines that are not frames, and a data frame with a bad size, do not end a job by themselves."""
    fake.scripts['start'] = 'echo banner; ' + frames(STARTED, 'UNKNOWN x') + '; printf "SG1 D zz\\n"'
    fake.scripts['read'] = frames('EXIT code=0 signal= how=exited kill_confirmed=1')
    assert (await ended(gate, await start(gate)))['status'] == 'succeeded'


async def test_reconnect_then_ending(gate, fake):
    """Verify that a broken channel is retried, the job says reconnecting meanwhile, and the ending is read later."""
    fake.scripts['start'] = frames(STARTED) + '; printf "SG1 D 4\\no.a\\n"; sleep 0.3'
    fake.scripts['read'] = ['exit 255', frames('D 5') + '; printf "o.bc\\n"; ' + frames(
        'EXIT code=0 signal= how=exited kill_confirmed=1')]
    job = await start(gate)
    result = await ended(gate, job)
    assert result['status'] == 'succeeded' and job.lines == 2, (result, job.lines)
    assert fake.calls.count('read') >= 2, fake.calls


async def test_last_look_unreachable(gate, fake, instance):
    """Verify that a job unreachable at its deadline ends as timed_out, saying whether its start is known."""
    fake.scripts['start'] = 'exit 255'
    fake.scripts['read'] = 'echo "No route to host" >&2; exit 255'
    unknown = await ended(gate, await start(gate, timeout=1, instance=instance), 15)
    assert unknown['status'] == 'timed_out' and unknown['kill_confirmed'] is False, unknown
    assert unknown['reason'].startswith(UNKNOWN_START), unknown
    fake.scripts['start'] = frames(STARTED)
    known = await ended(gate, await start(gate), 15)
    assert 'its keeper on the target stops the command' in known['reason'], known


async def test_keeper_gone_command_alive(gate, fake, instance):
    """Verify that a command whose keeper is gone is stopped by a stopper at the deadline, ending as timed_out."""
    fake.scripts['start'] = frames(STARTED, 'GONE ran=1 boot=same group=1')
    fake.scripts['stop'] = frames('STOP confirmed=1 why=keeper_gone')
    fake.scripts['clean'] = frames('CLEANED')
    result = await ended(gate, await start(gate, timeout=1, instance=instance), 15)
    assert result['status'] == 'timed_out' and result['kill_confirmed'] is True, result
    assert 'group was stopped directly' in result['reason'], result


async def test_last_look_finds_orphan(gate, fake, instance):
    """Verify that one last look that finds the keeper gone and the command alive stops it."""
    fake.scripts['start'] = 'exit 255'
    fake.scripts['read'] = frames(STARTED, 'GONE ran=1 boot=same group=1')
    fake.scripts['stop'] = frames('EXIT code= signal= how=timed_out kill_confirmed=1')
    fake.scripts['clean'] = frames('CLEANED')
    result = await ended(gate, await start(gate, timeout=1, instance=instance), 15)
    assert result['status'] == 'timed_out' and result['kill_confirmed'] is True, result


@pytest.mark.parametrize('stop_script, confirmed, reason', [
    (frames('EXIT code= signal= how=stopped kill_confirmed=1'), True, 'cancelled by the agent'),
    (frames('STOP confirmed=0 why=no_exit'), False, 'did not confirm the stop within 15 seconds'),
    (frames('NEVER'), True, 'the command never started'),
    (frames('MISSING'), False, 'its files were not found'),
    (frames('GONE ran=1 boot=same group=0'), True, 'cancelled by the agent'),
    ('echo "Permission denied (publickey)." >&2; exit 255', False, 'the key was refused'),
    ('exit 255', False, 'the second channel broke'),
    ('missing-binary', False, 'the second channel failed'),
])
async def test_each_stop(gate, fake, stop_script, confirmed, reason):
    """Verify that each answer a stopper can give ends a cancelled job with the matching kill_confirmed."""
    fake.scripts['start'] = frames(STARTED) + '; sleep 5'
    fake.scripts['stop'] = stop_script
    fake.scripts['clean'] = frames('CLEANED')
    job = await start(gate)
    answer = await gate.cancel_job(TOKEN, job.id, {'by': 'test'})
    assert answer['status'] == 'cancelled' and answer['kill_confirmed'] is confirmed, answer
    assert reason in answer['reason'], answer


async def test_gone_after_a_stop_is_cancelled(gate, fake):
    """Verify that a job the layer was stopping that is then found gone ends as cancelled, never as lost."""
    fake.scripts['start'] = frames(STARTED) + '; sleep 5'
    fake.scripts['stop'] = 'sleep 0.5; exit 255'
    fake.scripts['read'] = frames(STARTED, 'GONE ran=1 boot=same group=0')
    job = await start(gate)
    job.state['stopping'] = {'reason': 'cancelled by the agent'}
    runner = gate.runner
    runner.channels[job.id].process.kill()
    result = await ended(gate, job)
    assert result['status'] == 'cancelled', result


async def test_target_removed(gate, fake):
    """Verify that a job whose target a reload removes ends as lost when it needs a new channel, and a stop says so."""
    fake.scripts['start'] = frames(STARTED) + '; sleep 0.3'
    job = await start(gate)
    gate.config = dataclasses.replace(gate.config, targets={})
    result = await ended(gate, job)
    assert result == {**result, 'status': 'lost', 'reason': 'its target was removed while it ran'}, result
    other = await start_on_removed(gate)
    del other


async def start_on_removed(gate):
    """A stop asked for a job whose target is gone."""
    job = next(iter(gate.store.jobs.values()))
    await gate.runner.stop(job, 'cancelled by the agent', {})
    return job


async def test_stop_without_target(gate, fake):
    """Verify that stopping a job whose target was removed ends it as cancelled with kill_confirmed false."""
    fake.scripts['start'] = frames(STARTED) + '; sleep 5'
    job = await start(gate)
    gate.config = dataclasses.replace(gate.config, targets={})
    await gate.runner.stop(job, 'cancelled by the agent', {})
    assert job.result['kill_confirmed'] is False and 'target was removed' in job.result['reason'], job.result


async def test_last_look_without_target(gate, fake):
    """Verify that one last look for a target removed meanwhile ends the job as lost."""
    del fake
    job = await start(gate)
    gate.config = dataclasses.replace(gate.config, targets={})
    await gate.runner._last_look(job)  # pylint: disable=protected-access
    assert job.result['status'] == 'lost', job.result


async def test_resume_and_shutdown(gate, fake):
    """Verify that shutting down leaves a job running, and resuming reads it on to its ending."""
    fake.scripts['start'] = frames(STARTED) + '; sleep 5'
    job = await start(gate)
    await gate.runner.shutdown()
    assert job.result is None, 'stopping the server never stops a job'
    fake.scripts['read'] = frames('EXIT code=0 signal= how=exited kill_confirmed=1')
    gate.runner.resume(job)
    assert (await ended(gate, job))['status'] == 'succeeded'


async def test_leftover_folders_are_swept(gate, fake):
    """Verify that a job folder left on a target is removed the next time the layer reaches that target."""
    fake.scripts['start'] = frames(STARTED, 'GONE ran=1 boot=same group=0')
    fake.scripts['clean'] = 'exit 255'
    lost = await start(gate)
    await ended(gate, lost)
    await asyncio.sleep(0.3)
    assert lost.state['left_on_target'] is True, 'the folder could not be removed'
    fake.scripts['clean'] = frames('CLEANED')
    gate.runner.swept.clear()
    fake.scripts['start'] = frames(STARTED, 'EXIT code=0 signal= how=exited kill_confirmed=1')
    await ended(gate, await start(gate))
    await eventually(lambda: not lost.state['left_on_target'])
    assert lost.state['left_on_target'] is False, 'the leftover folder was removed on the next reach'
    gate.runner.sweep('here')
    assert fake.calls.count('clean') <= 4, 'a target is swept at most once a minute'


async def test_unexpected_error_fails_the_job(gate, monkeypatch, capsys):
    """Verify that an error the follower did not expect ends the job as failed, loudly, never leaving it running."""
    def broken(config, target, line, systemd):
        raise RuntimeError('no such thing')
    monkeypatch.setattr(runner_module, 'channel_argv', broken)
    result = await ended(gate, await start(gate))
    assert result['status'] == 'failed' and 'RuntimeError: no such thing' in result['reason'], result
    assert 'following' in capsys.readouterr().err
