"""Real SSH behaves as the fake runner assumes: host keys, `from=`, jump hosts, `target test` and slow connections."""
# pylint: disable=redefined-outer-name
import asyncio
import subprocess

import pytest

from shell_gate import gate as gate_module
from shell_gate.cli.admin import jump_init, jump_test, reach_all, scan_host_key, target_add, target_test
from shell_gate.config import parse_config
from tests.helpers import USER, Call, events

pytestmark = pytest.mark.integration

OTHER_KEY = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl'


async def test_a_changed_host_key_is_refused_before_anything_runs(lab):
    """Verify that a host key that no longer matches the pinned one stops the job before anything runs."""
    lab.setup.paths.known_hosts.write_text(f'[127.0.0.1]:{lab.sshd.port} {OTHER_KEY}\n')
    final = await lab.run('ssh', 'sample.echo', {'text': 'x'})
    assert (final['status'], final.get('exit_code')) == ('failed', None), final
    assert 'host key for ssh changed; run shell-gate target add ssh to confirm the new key' in final['reason'], final
    assert not list(lab.jobs_dir['ssh'].iterdir()), 'nothing reached the target'


async def test_a_host_key_never_pinned_is_refused(lab):
    """Verify that a target whose key is in no file of the instance is refused, whatever else may know it."""
    lab.setup.paths.known_hosts.write_text('')
    final = await lab.run('ssh', 'sample.echo', {'text': 'x'})
    assert final['status'] == 'failed' and 'no host key is pinned for it' in final['reason'], final


async def test_a_key_used_from_the_wrong_address_is_refused(lab):
    """Verify that `from=` refuses the key from any address but the one it names."""
    lines = lab.sshd.authorized.read_text().replace('from="127.0.0.1"', 'from="127.0.0.2"')
    lab.sshd.authorized.write_text(lines)
    final = await lab.run('ssh', 'sample.echo', {'text': 'x'})
    assert final['status'] == 'failed' and 'the key was refused' in final['reason'], final


async def test_a_jump_host_forwards_but_runs_nothing(lab):
    """Verify that a jump host key with the line `jump init` prints forwards to a target but runs no command there."""
    lab.reload(jump_hosts={'jumper': {'host': '127.0.0.1', 'port': lab.sshd.port, 'user': USER}})
    config = parse_config(lab.setup.raw, lab.setup.paths)
    jump_init(lab.setup.paths, config, 'jumper', from_address='127.0.0.1', say=lab.authorize, audit=lab.audit)
    targets = dict(lab.setup.config['targets'])
    targets['behind'] = dict(targets['ssh'], jump='jumper')
    behind_key = lab.setup.paths.target_key('behind')
    behind_key.write_bytes(lab.setup.paths.target_key('ssh').read_bytes())
    behind_key.chmod(0o600)
    lab.setup.paths.known_hosts.write_text(lab.sshd.known_hosts_line() + '\n')
    lab.reload(targets=targets, target_groups={'all': sorted(targets)})
    final = await lab.run('behind', 'sample.echo', {'text': 'through the jump'})
    assert final['status'] == 'succeeded' and final['tail'].startswith('1  through the jump'), final
    said = []
    assert await jump_test(lab.setup.paths, lab.gate.config, 'jumper', launcher=lab.launcher, say=said.append,
                           audit=lab.audit), said
    assert not any('can run commands there' in line for line in said), said


async def test_a_broader_jump_key_gives_a_warning(lab):
    """Verify that a jump host key that can run commands makes `jump test` warn, and carry on."""
    lab.reload(jump_hosts={'jumper': {'host': '127.0.0.1', 'port': lab.sshd.port, 'user': USER}})
    config = parse_config(lab.setup.raw, lab.setup.paths)
    printed = []
    jump_init(lab.setup.paths, config, 'jumper', from_address='127.0.0.1', say=printed.append, audit=lab.audit)
    line = next(item for item in printed if item.startswith('restrict'))
    lab.sshd.allow(line.replace(',command="false"', ''))
    said = []
    assert await jump_test(lab.setup.paths, config, 'jumper', launcher=lab.launcher, say=said.append, audit=lab.audit)
    warning = ('the key for jump host jumper can run commands there; a copy of it could too. '
               'The line jump init prints allows forwarding only.')
    assert warning in said and events(lab.setup.storage, 'warning')[-1]['text'] == warning, said


@pytest.mark.parametrize('kind', ['ssh', 'self', 'other'])
async def test_target_test_passes_on_a_real_target(lab, kind):
    """Verify that `target test` passes every step against a real target of each protocol."""
    if kind == 'other' and lab.run_as is None:  # pragma: no cover - only without the test user
        pytest.skip('no separate run_as user on this machine')
    said = []
    ok = await target_test(lab.setup.paths, lab.gate.config, kind, launcher=lab.launcher, say=said.append,
                           audit=lab.audit)
    assert ok, said
    assert events(lab.setup.storage, 'target_test')[-1]['ok'] is True, 'the test is logged'
    assert not lab.store.load_all(), 'target test makes no job'


class SessionKiller:
    """The real runner, but the test job's keeper and command die when their first channel closes.

    This is what systemd-logind's `KillUserProcesses=yes` does, which needs root to turn on, so the test does it.
    """

    def __init__(self, inner, jobs_dir):
        self.inner = inner
        self.jobs_dir = jobs_dir

    async def __call__(self, argv, stdin, *, new_session):
        if Call(list(argv), stdin, new_session).mode == 'status':
            for started in self.jobs_dir.glob('*/started'):
                for line in started.read_text().splitlines():
                    pid = line.split()[1]
                    subprocess.run(['kill', '-KILL', '--', f'-{pid}' if line.startswith('group') else pid],
                                   check=False, capture_output=True)
        return await self.inner(argv, stdin, new_session=new_session)


async def test_target_test_fails_on_a_target_that_ends_a_sessions_processes(lab):
    """Verify that `target test` fails with its own line on a target that ends a session's processes, naming the fix."""
    said = []
    killer = SessionKiller(lab.launcher, lab.jobs_dir['ssh'])
    ok = await target_test(lab.setup.paths, lab.gate.config, 'ssh', launcher=killer, say=said.append, audit=lab.audit)
    text = '\n'.join(said)
    assert not ok and 'did not survive its connection' in text and 'KillExcludeUsers' in text, text


async def test_startup_reports_every_target_and_starts_anyway(lab):
    """Verify that startup checks every target as `target test` does, and an unreachable one does not stop it."""
    targets = dict(lab.setup.config['targets'])
    targets['down'] = {'protocol': 'ssh', 'description': 'Switched off.', 'host': '127.0.0.1', 'port': 1,
                       'user': USER}
    lab.reload(targets=targets, target_groups={'all': sorted(targets)})
    (lab.setup.paths.keys / 'target-down_ed25519').write_bytes(lab.setup.paths.target_key('ssh').read_bytes())
    (lab.setup.paths.keys / 'target-down_ed25519').chmod(0o600)
    with lab.setup.paths.known_hosts.open('a') as known:
        known.write(f'[127.0.0.1]:1 {lab.sshd.host_key_line}\n')
    said = []
    results = await reach_all(lab.setup.paths, lab.gate.config, launcher=lab.launcher, say=said.append,
                              audit=lab.audit)
    assert results == {'down': False, 'ssh': True}, results
    assert any('down' in line and 'cannot be reached at that address and port' in line for line in said), said
    final = await lab.run('down', 'sample.echo', {'text': 'x'})
    assert final['status'] == 'failed' and 'cannot be reached' in final['reason'], final


class SlowLauncher:
    """The real runner, opening each channel only after a pause, as a target slow to accept the connection does."""

    def __init__(self, inner, pause, refuse=False):
        self.inner = inner
        self.pause = pause
        self.refuse = refuse

    async def __call__(self, argv, stdin, *, new_session):
        await asyncio.sleep(self.pause)
        if self.refuse:
            self.inner.unreachable_until = float('inf')
        return await self.inner(argv, stdin, new_session=new_session)


async def test_a_slow_connection_answers_connecting_then_follows(lab, monkeypatch):
    """Verify that past `run_command`'s budget, a job still connecting is `running` with `connecting: true`."""
    monkeypatch.setattr(gate_module, 'BUDGET_S', 1.0)
    lab.runner.launcher = SlowLauncher(lab.launcher, 2.5)
    answer = await lab.start('ssh', 'sample.echo', {'text': 'late'}, wait_s=30)
    assert (answer['status'], answer.get('connecting')) == ('running', True), answer
    final = await lab.final(answer['job_id'])
    assert final['status'] == 'succeeded', final


async def test_a_connection_that_never_opens_fails_with_no_exit_code(lab, monkeypatch):
    """Verify that a job whose channel never opens ends `failed`, with no exit code."""
    monkeypatch.setattr(gate_module, 'BUDGET_S', 1.0)
    lab.runner.launcher = SlowLauncher(lab.launcher, 2.0, refuse=True)
    answer = await lab.start('ssh', 'sample.echo', {'text': 'never'}, wait_s=30)
    assert answer.get('connecting') is True, answer
    final = await lab.final(answer['job_id'])
    assert (final['status'], final.get('exit_code')) == ('failed', None), final


async def test_a_time_zone_change_never_makes_a_jobs_process_look_like_another(lab):
    """Verify that after the target's time zone changes, a stop still reaches the job's own processes."""
    answer = await lab.start('ssh', 'tough.sleeper', {'seconds': 300})
    await lab.until(lambda: lab.state(answer['job_id']).group_leader is not None)
    before = dict(lab.sshd.env)
    lab.sshd.restart(dict(before, TZ='Pacific/Kiritimati'))
    try:
        cancelled = await lab.gate.cancel_job('agent-vm', job_id=answer['job_id'])
    finally:
        lab.sshd.restart(before)
    assert (cancelled['status'], cancelled['kill_confirmed']) == ('cancelled', True), cancelled


async def test_target_add_scans_and_pins_the_real_host_key(lab):
    """Verify that `target add` reads the key a real server offers, shows its fingerprint and pins it after a yes."""
    assert await scan_host_key(lab.setup.paths, '127.0.0.1', lab.sshd.port, None) == [lab.sshd.known_hosts_line()]
    lab.setup.paths.known_hosts.write_text('')
    said = []
    assert await target_add(lab.setup.paths, lab.gate.config, 'ssh', ask=lambda question: 'y', say=said.append,
                            audit=lab.audit), said
    assert lab.setup.paths.known_hosts.read_text() == lab.sshd.known_hosts_line() + '\n', 'the real key is pinned'
    final = await lab.run('ssh', 'sample.echo', {'text': 'pinned'})
    assert final['status'] == 'succeeded', final
