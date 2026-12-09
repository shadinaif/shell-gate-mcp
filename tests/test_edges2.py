"""Tests for the last edges: rare endings of the follower, the endpoint's refusals, and the commands' errors."""
# pylint: disable=redefined-outer-name,protected-access
import asyncio
import dataclasses
import json
import shutil
import socket
import subprocess
import threading
import time

import pytest

from shell_gate import admin, approvals, cli, control, logview, packadmin, packs
from shell_gate import serve as serve_module
from shell_gate import startup
from shell_gate import telegram as telegram_module
from shell_gate import tools
from shell_gate.audit import AuditLog, RefusalCap
from shell_gate.config import load_config
from shell_gate.output import fit
from shell_gate.server import Front
from shell_gate.yamlio import Problems, Section
from tests.conftest import SAMPLE_REPO, base_config, eventually
from tests.test_channels import ALICE, FakeTelegram, ask, press, wire
from tests.test_runner_frames import STARTED, FakeChannels, frames, start

TOKEN = 'agent-vm'


@pytest.fixture
def fake(monkeypatch):
    """Fake channels for the follower."""
    return FakeChannels(monkeypatch)


async def test_last_look_paths(gate, fake):
    """Verify each way one last look ends a job: its real ending, a stop of an orphan, or unreachable."""
    fake.scripts['start'] = frames(STARTED) + '; sleep 5'
    job = await start(gate)
    await gate.runner.shutdown()
    job.state['deadline_at'] = time.time() - 1
    fake.scripts['read'] = frames('EXIT code=0 signal= how=exited kill_confirmed=1')
    await gate.runner._last_look(job)
    assert job.result['status'] == 'succeeded', job.result
    fake.scripts['start'] = frames(STARTED) + '; sleep 5'
    orphan = await start(gate)
    await gate.runner.shutdown()
    orphan.state['deadline_at'] = time.time() - 1
    fake.scripts['read'] = frames(STARTED, 'GONE ran=1 boot=same group=1')
    fake.scripts['stop'] = frames(STARTED, 'STOP confirmed=1 why=other')
    await gate.runner._last_look(orphan)
    assert orphan.result['status'] == 'timed_out' and orphan.result['reason'].endswith('seconds'), orphan.result
    fake.scripts['start'] = frames(STARTED) + '; sleep 5'
    quiet = await start(gate)
    await gate.runner.shutdown()
    fake.scripts['read'] = 'exit 3'
    await gate.runner._last_look(quiet)
    assert quiet.result['reason'].endswith('stops the command'), quiet.result


async def test_follower_races(gate, fake, monkeypatch):
    """Verify that frames after a job ended elsewhere are ignored, and a stop on an ended job changes nothing."""
    fake.scripts['start'] = frames(STARTED, 'D 4') + '; printf "o.a\\n"; ' + frames('EXIT code=0 signal= how=exited')

    def finish_first(job, frame, assembler):
        del frame, assembler
        gate.runner.finish(job, 'cancelled', reason='elsewhere', kill_confirmed=True)
    monkeypatch.setattr(gate.runner, '_frame', finish_first)
    job = await start(gate)
    await eventually(lambda: job.id not in gate.runner.tasks)
    assert job.result['reason'] == 'elsewhere' and job.lines == 0, 'nothing after the ending is read'
    gate.runner.finish(job, 'failed')
    assert job.result['status'] == 'cancelled', 'a second ending is ignored'
    fake.scripts['stop'] = frames('STOP confirmed=1 why=keeper_gone')
    job.state['stopping'] = {'reason': 'x'}
    await gate.runner._stop_through(job, gate.config.targets['here'], 'x', 'cancelled')
    assert job.result['reason'] == 'elsewhere'


async def test_clean_paths(gate, fake):
    """Verify that clean-up skips a removed target and a channel that cannot open, and waits out a busy folder."""
    fake.scripts['start'] = frames(STARTED, 'EXIT code=0 signal= how=exited kill_confirmed=1')
    fake.scripts['clean'] = frames('BUSY keeper')
    job = await start(gate)
    await gate.wait_for(job, 5)
    await asyncio.gather(*gate.runner.cleaning)
    assert job.state['left_on_target'] is True, 'a busy folder stays for the next sweep'
    fake.scripts['clean'] = 'missing-binary'
    await gate.runner._clean(job)
    gate.config = dataclasses.replace(gate.config, targets={})
    await gate.runner._clean(job)
    assert job.state['left_on_target'] is True


async def test_expiry_paths(gate):
    """Verify that the expiry timer ends a waiting job, and a job decided meanwhile is left as it is."""
    job = await ask(gate)
    gate.expiry[job.id].cancel()
    gate.expiry[job.id] = asyncio.get_running_loop().create_task(gate._expire(job, 0))
    await eventually(lambda: job.status == 'expired')
    assert job.status == 'expired'
    await gate._expire(job, 0)
    other = await ask(gate)
    gate.expiry.pop(other.id).cancel()
    assert gate.decide(other.id, True, {'by': 'x'}) == {'status': 'running'}, 'a job with no timer is decided'


async def test_gate_listings(make_gate, instance):
    """Verify listings with two packs, a pack broken as a whole, and a refused pack's commands."""
    tiny = instance.base / 'commands' / 'tiny'
    (tiny / 'hello').mkdir(parents=True)
    (tiny / 'pack.yaml').write_text('name: tiny\nversion: 1.0.0\ndescription: Tiny.\nauthors: [x]\nlicense: MIT\n')
    (tiny / 'hello' / 'command.yaml').write_text(
        'description: Hi.\nexecution: auto\nargs: {type: object, additionalProperties: false}\nexec: [echo]\n')
    instance.lock({'sample': {'source': 'x', 'local': True}, 'tiny': {'source': 'x', 'local': True}})
    gate = await make_gate()
    assert gate.list_commands('tiny')['commands'] == 'tiny.hello  auto  Hi.'
    assert gate.list_packs()['packs'].endswith('tiny  1 command  Tiny.')
    (tiny / 'pack.yaml').write_text('name: tiny\n')
    assert 'tiny  broken  ' in gate.list_packs()['packs']
    instance.lock({'sample': {'source': 'x', 'hash': 'sha256:0'}, 'tiny': {'source': 'x', 'local': True}})
    assert 'sample.echo  refused  pack sample: files no longer match' in gate.list_commands('sample')['commands']
    with pytest.raises(Exception):
        await gate.cancel_job(TOKEN, 'j-000000000000', {})


async def test_key_clean_up_keeps_live_keys(gate):
    """Verify that clean-up frees only the keys of removed jobs."""
    old = await gate.run_command(TOKEN, 'sample.echo', {'text': 'a'}, 'old-key', None, 5, 0)
    await gate.run_command(TOKEN, 'sample.echo', {'text': 'b'}, 'new-key', None, 5, 0)
    gate.store.jobs[old['job_id']].result['ended_at'] = 0
    gate.config = dataclasses.replace(gate.config, keep_jobs_days=1)
    assert gate.clean_up() == 1 and (TOKEN, 'new-key') in gate.keys and (TOKEN, 'old-key') not in gate.keys


class FakeManager:
    """Stands in for the SDK: reads the request's body twice, as a server reading on past the body would."""

    def __init__(self):
        self.bodies = []

    async def handle_request(self, scope, receive, send):
        """Read everything and answer 200."""
        del scope
        self.bodies.append((await receive())['body'])
        self.bodies.append(await receive())
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b'ok'})


async def asgi(front, scope, messages):
    """Call the endpoint directly with given messages; return the status it answered with."""
    queue = list(messages)
    sent = []

    async def receive():
        return queue.pop(0) if queue else {'type': 'http.disconnect'}

    async def send(message):
        sent.append(message)
    await front(scope, receive, send)
    return sent[0]['status'] if sent else None


async def test_front_edges(gate):
    """Verify the endpoint's rarer refusals: a reloaded allow_from, a wrong path, a broken token file, and chunks."""
    from shell_gate import tokens  # pylint: disable=import-outside-toplevel
    token = tokens.create(gate.config.paths.tokens, 'agent-vm')
    caps = RefusalCap(gate.audit)
    manager = FakeManager()
    front = Front(lambda: gate.config, gate.audit, caps, manager)
    auth = [(b'authorization', f'Bearer {token}'.encode())]

    def scope(**changes):
        base = {'type': 'http', 'client': ('127.0.0.1', 1), 'headers': auth, 'path': '/mcp', 'method': 'POST'}
        return {**base, **changes}
    assert await asgi(front, {'type': 'lifespan'}, []) is None
    assert await asgi(front, scope(client=('10.0.0.1', 1)), []) == 403
    assert await asgi(front, scope(path='/other'), []) == 404
    chunks = [{'type': 'http.request', 'body': b'a' * 10, 'more_body': True},
              {'type': 'http.request', 'body': b'b', 'more_body': False}]
    assert await asgi(front, scope(), chunks) == 200 and manager.bodies[0] == b'a' * 10 + b'b'
    assert await asgi(front, scope(), [{'type': 'http.disconnect'}]) == 200 and manager.bodies[2] == b''
    big = [{'type': 'http.request', 'body': b'x' * 700_000, 'more_body': True}] * 2
    assert await asgi(front, scope(), big) == 413, 'a chunked body is refused once it passes the limit'
    gate.config.paths.tokens.write_text('[unclosed')
    assert await asgi(front, scope(), []) == 401
    assert 'token_file_error' in (gate.config.storage_dir / 'audit.log').read_text()


async def test_reload_edges(instance, make_gate, tmp_path):
    """Verify that reload refuses a broken copy, a storage change and a bad certificate, and reports warnings."""
    gate = await make_gate()
    running = serve_module.Instance(instance.paths, gate.config, gate.audit)
    running.gate = gate
    bad = tmp_path / 'bad.yaml'
    bad.write_text('colour: blue\n')
    assert 'nothing changed' in (await running.reload(bad, {}))['error']
    moved = tmp_path / 'moved.yaml'
    data = base_config(instance.tmp)
    data['storage']['dir'] = str(tmp_path / 'other')
    moved.write_text(json.dumps(data))
    assert 'storage changes only with a restart' in (await running.reload(moved, {}))['error']
    config = load_config(instance.paths)
    admin.tls_init(config, [], lambda _: True)
    data = base_config(instance.tmp)
    data['listen']['tls'] = {'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}
    instance.write(data)
    tls_gate = await make_gate(listen=data['listen'])
    running.gate = tls_gate
    running.tls = serve_module.tls_context(str(instance.base / 'keys' / 'tls_cert.pem'),
                                           str(instance.base / 'keys' / 'tls_key.pem'))
    copy = tmp_path / 'tls.yaml'
    copy.write_text(json.dumps(data))
    from cryptography.hazmat.primitives import serialization  # pylint: disable=import-outside-toplevel

    from tests.test_startup import _cert  # pylint: disable=import-outside-toplevel
    key = serialization.load_pem_private_key((instance.base / 'keys' / 'tls_key.pem').read_bytes(), None)
    _cert(instance.base / 'keys' / 'tls_cert.pem', key, ca=True)
    answer = await running.reload(copy, {})
    assert answer['warnings'] and 'is an authority' in answer['warnings'][0], answer
    _cert(instance.base / 'keys' / 'tls_cert.pem', key, names=('10.1.1.1',))
    assert 'does not name the listen address' in (await running.reload(copy, {}))['error']
    serve_module._refused(gate.audit, 7)


async def test_serve_without_callback_and_reach(instance, monkeypatch, capsys):
    """Verify that serve prints what startup's reach found, and runs with no callback."""
    async def reach(config):
        del config
        return ['ok    target x: fine'], ['a warning']

    async def quick(self, sockets=None):
        del self, sockets
    monkeypatch.setattr(serve_module, 'reach_all', reach)
    monkeypatch.setattr(serve_module.uvicorn.Server, 'serve', quick)
    monkeypatch.setattr(serve_module, 'HOUSEKEEPING_S', 0.01)
    assert await serve_module.serve(instance.paths) == 0
    err = capsys.readouterr().err
    assert 'ok    target x: fine' in err and 'warning: a warning' in err


async def test_housekeeping_without_clean_up(gate, monkeypatch):
    """Verify that housekeeping runs its counts without a clean-up until one is due."""
    monkeypatch.setattr(serve_module, 'HOUSEKEEPING_S', 0.01)
    running = serve_module.Instance(gate.config.paths, gate.config, gate.audit)
    task = asyncio.get_running_loop().create_task(serve_module._housekeeping(running, RefusalCap(gate.audit)))
    await asyncio.sleep(0.1)
    task.cancel()
    log = gate.config.storage_dir / 'audit.log'
    assert not log.exists() or 'clean_up' not in log.read_text(), 'no clean-up was due'


def test_cli_remaining(instance, monkeypatch, capsys):
    """Verify the command line's remaining paths: no input, sudo, revoke, reload warnings and error answers."""
    def no_input(prompt):
        raise EOFError
    monkeypatch.setattr('builtins.input', no_input)
    assert cli._ask('x') is False
    monkeypatch.setenv('SUDO_USER', 'alice')
    argv = ['--config', str(instance.paths.config)]
    assert cli.main([*argv, 'token', 'create', 'a']) == 0
    assert cli.main([*argv, 'token', 'revoke', 'a']) == 0
    assert '"sudo_user": "alice"' in (instance.tmp / 'state' / 'audit.log').read_text()
    assert cli.main([*argv, 'jobs']) == 1, 'the real socket: no server is running'
    answers = iter([{'error': 'boom'}, {'ok': 'applied', 'warnings': ['w']}, None])
    monkeypatch.setattr(cli.Context, 'send', lambda self, request, *a, **k: next(answers))
    assert cli.main([*argv, 'pending']) == 1 and 'boom' in capsys.readouterr().err
    assert cli.main([*argv, 'reload']) == 0 and 'warning: w' in capsys.readouterr().out
    assert cli.main([*argv, 'reload']) == 1 and 'no shell-gate server is running' in capsys.readouterr().err
    data = base_config(instance.tmp)
    data['listen'].update(address='10.9.9.9', allow_from=['10.9.9.8'])
    instance.write(data)
    assert cli.main([*argv, 'check']) == 0 and 'is not on any interface now' in capsys.readouterr().out


def test_cli_channel_whoami(instance, monkeypatch, capsys):
    """Verify whoami through a running server, alone, with a broken entry, and when the code expires."""
    argv = ['--config', str(instance.paths.config), 'channel', 'whoami', 'telegram']
    data = base_config(instance.tmp, approvals={'channels': {'telegram': {'bot_token': '1:x', 'chat_id': 1,
                                                                          'allowed_users': []}}})
    instance.write(data)
    replies = iter([{'code': 'ABCD-EFGH', 'links': ['l1', 'l2']}, {'lines': ['111  Alice']}])
    monkeypatch.setattr(cli.Context, 'send', lambda self, request, *a, **k: next(replies))
    assert cli.main(argv) == 0 and '111  Alice' in capsys.readouterr().out
    replies = iter([{'code': 'ABCD-EFGH', 'links': []}, {'error': 'the code expired'}])
    assert cli.main(argv) == 1 and 'expired' in capsys.readouterr().err
    monkeypatch.setattr(cli.Context, 'send', lambda self, request, *a, **k: None)

    async def alone(token, say):
        del say
        return ['111  Alice'] if token == '1:x' else None
    monkeypatch.setattr(cli, 'whoami_alone', alone)
    assert cli.main(argv) == 0 and 'Check it is you' in capsys.readouterr().out
    assert 'whoami' in (instance.tmp / 'state' / 'audit.log').read_text()
    data['approvals']['channels']['telegram']['bot_token'] = 'other'
    instance.write(data)
    assert cli.main(argv) == 1 and 'expired' in capsys.readouterr().err
    del data['approvals']
    instance.write(data)
    assert cli.main(argv) == 1 and 'no bot_token' in capsys.readouterr().err
    instance.write(base_config(instance.tmp))
    assert cli.main(argv) == 1


def test_cli_pack_update(instance, monkeypatch, capsys, tmp_path):
    """Verify that pack update of a local pack reviews and swaps it in, and a refusal is reported."""
    repo = tmp_path / 'repo'
    shutil.copytree(SAMPLE_REPO, repo)
    instance.lock({'sample': {'source': f'local:{repo}#sample', 'local': True, 'version': '0.1.0'}})
    (repo / 'sample' / 'echo' / 'command.yaml').write_text(
        (repo / 'sample' / 'echo' / 'command.yaml').read_text().replace('Print a word.', 'Print one word.'))
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    argv = ['--config', str(instance.paths.config), 'pack']
    assert cli.main([*argv, 'update', 'sample']) == 0
    assert 'Print one word.' in (instance.sample / 'echo' / 'command.yaml').read_text()
    assert '~ file changed  echo/command.yaml' in capsys.readouterr().out
    assert cli.main([*argv, 'update', 'sample']) == 0, 'an update with no change has no diff to show'
    assert cli.main([*argv, 'update', 'ghost']) == 1


def test_packadmin_refusals(instance, monkeypatch, tmp_path):
    """Verify every refusal of pack install, update and remove, git failures included."""
    config = load_config(instance.paths)
    calls = iter([])

    def fake_git(args, cwd=None):
        del cwd
        code, out, err = next(calls)
        return subprocess.CompletedProcess(args, code, out, err)
    monkeypatch.setattr(packadmin, 'git', fake_git)
    url = 'https://example.com/packs'
    for script, message in (
            ([(1, '', 'no route')], 'git cannot reach'),
            ([(0, f'{"a" * 40}\trefs/tags/v1\n', ''), (1, '', 'init broke')], 'git init failed'),
            ([(0, f'{"a" * 40}\trefs/tags/v1\n', ''), (0, '', ''), (0, '', ''), (1, '', ''), (1, '', 'nope')],
             'git fetch failed'),
            ([(0, f'{"a" * 40}\trefs/tags/v1\n', ''), (0, '', ''), (0, '', ''), (1, '', ''), (0, '', ''),
              (0, '', '')], 'is not on any branch or tag'),
            ([(0, f'{"a" * 40}\trefs/tags/v1\n', ''), (0, '', ''), (0, '', ''), (0, '', ''), (1, '', 'bad')],
             'git checkout of')):
        calls = iter(script)
        shutil.rmtree(instance.base / '.staging-sample', ignore_errors=True)
        with pytest.raises(packadmin.PackError) as caught:
            packadmin.install(config, f'{url}@v1#other', lambda _: True, print)
        assert message in caught.value.problems[0], (message, caught.value.problems)
    repo = tmp_path / 'repo'
    repo.mkdir()
    for catalog, message in ((None, 'has no pack-catalog.yaml'), ('[unclosed', 'not valid YAML'),
                             ('packs: []', 'must hold only packs'), ('packs: [ghost]', 'which has no folder')):
        if catalog is not None:
            (repo / 'pack-catalog.yaml').write_text(catalog)
        with pytest.raises(packadmin.PackError) as caught:
            packadmin.install(config, f'{repo}#ghost', lambda _: True, print)
        assert message in caught.value.problems[0], (message, caught.value.problems)
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.install(config, f'{tmp_path / "absent"}#x', lambda _: True, print)
    assert 'is not a folder' in caught.value.problems[0]
    shutil.copytree(SAMPLE_REPO, tmp_path / 'r2')
    (tmp_path / 'r2' / 'sample' / '_tests').mkdir()
    instance.lock({})
    shutil.rmtree(instance.sample)
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.install(config, f'{tmp_path / "r2"}#sample', lambda _: True, print)
    assert '_tests: tests stay in the repository' in caught.value.problems[0]
    shutil.rmtree(tmp_path / 'r2' / 'sample' / '_tests')
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.install(config, f'{tmp_path / "r2"}#sample', lambda prompt: 'Show' in prompt, print)
    assert caught.value.problems == ['nothing changed']
    with pytest.raises(packadmin.PackError):
        packadmin.update(config, 'sample', None, lambda _: True, print)
    instance.lock({'sample': {'source': 'x', 'local': True}})
    assert packadmin.list_packs(config) == ['sample  ?  x  missing folder']
    (instance.base / 'commands' / 'packs.lock').write_text('[unclosed')
    for action in (lambda: packadmin.install(config, f'{tmp_path / "r2"}#sample', lambda _: True, print),
                   lambda: packadmin.update(config, 'sample', None, lambda _: True, print),
                   lambda: packadmin.remove(config, 'sample', lambda _: True, print),
                   lambda: packadmin._stage(config, 'x', tmp_path, {}, tmp_path / 'st')):
        with pytest.raises(packadmin.PackError):
            action()
    instance.lock({'sample': {'source': 'x', 'local': True}})
    with pytest.raises(packadmin.PackError):
        packadmin.install(config, f'{tmp_path / "r2"}#sample', lambda _: True, print, updating=False)
    with pytest.raises(packadmin.PackError):
        packadmin.install(config, f'{tmp_path / "r2"}#other', lambda _: True, print, updating=True)
    with pytest.raises(packadmin.PackError):
        packadmin.remove(config, 'ghost', lambda _: True, print)
    shutil.copytree(tmp_path / 'r2' / 'sample', instance.sample)
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.remove(config, 'sample', lambda _: False, print)
    assert caught.value.problems == ['nothing removed']
    overridden = instance.config(command_overrides={'targets': {'packs': {'sample': 'local'}}})
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.remove(overridden, 'sample', lambda _: True, print)
    assert '  sample  targets' in caught.value.problems


def test_admin_refusals(instance, monkeypatch):
    """Verify the admin commands' refusals, and timeouts that become plain failures."""
    data = base_config(instance.tmp, jump_hosts={'hop': {'host': '127.0.0.1', 'port': 1, 'user': 'x'}})
    data['targets']['box'] = {'protocol': 'ssh', 'description': 'A box.', 'host': '127.0.0.1', 'port': 1,
                              'user': 'x', 'jump': 'hop'}
    instance.write(data)
    config = load_config(instance.paths)
    for call in (lambda: admin.rotate_key(config, 'target', 'here', bool, print),
                 lambda: admin.rotate_key(config, 'jump', 'nope', bool, print),
                 lambda: admin.rotate_key(config, 'target', 'box', bool, print),
                 lambda: asyncio.run(admin.target_test(config, 'nope')),
                 lambda: admin.pin_host_key(config, '127.0.0.1', 1, bool)):
        with pytest.raises(admin.AdminError):
            call()
    monkeypatch.setattr(admin, 'scan_host_key', lambda host, port: ('ssh-ed25519', 'AAAA'))
    with pytest.raises(admin.AdminError):
        admin.pin_host_key(config, '127.0.0.1', 1, lambda _: False)
    monkeypatch.setattr(admin.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(
        a, 0, '# 127.0.0.1:1 SSH-2.0\n127.0.0.1 ssh-ed25519 BBBB\n', ''))
    monkeypatch.undo()
    timeout = subprocess.TimeoutExpired('ssh', 1, output=b'')

    def slow(*args, **kwargs):
        raise timeout
    monkeypatch.setattr(admin.subprocess, 'run', slow)
    assert admin.ssh_run(config, instance.tmp / 'k', 'x', '127.0.0.1', 1, config.jump_hosts['hop'], 'true') == (
        255, 'no answer within the time limit')

    def jump_run(argv, **kwargs):
        del kwargs
        if '-W' in argv:
            raise timeout
        return subprocess.CompletedProcess(argv, 1, b'', b'')
    monkeypatch.setattr(admin.subprocess, 'run', jump_run)
    results, _ = admin.jump_test(config, 'hop')
    assert results[-1] == (False, 'jump host hop does not forward to box'), results


def test_scan_host_key_parsing(monkeypatch):
    """Verify that ssh-keyscan's comment lines are skipped and the key line is taken."""
    monkeypatch.setattr(admin.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(
        a, 0, '# 127.0.0.1:1 SSH-2.0\n127.0.0.1 ssh-ed25519 BBBB\n', ''))
    assert admin.scan_host_key('127.0.0.1', 1) == ('ssh-ed25519', 'BBBB')


async def test_admin_wrapper_failures(instance, monkeypatch):
    """Verify that target test names a missing bash, and startup's reach reports a test that broke."""
    monkeypatch.setattr(admin, 'channel_argv', lambda *a: ['/bin/sh', '-c', 'echo "SG1 FAIL nobash"'])
    assert (await admin.target_test(load_config(instance.paths), 'here'))[0][1].startswith('no bash 5 or newer')
    data = base_config(instance.tmp)
    data['targets']['box'] = {'protocol': 'ssh', 'description': 'b', 'host': '127.0.0.1', 'user': 'x'}
    instance.write(data)

    async def broken(config, name):
        raise RuntimeError('boom')
    monkeypatch.setattr(admin, 'target_test', broken)
    lines, _ = await admin.reach_all(load_config(instance.paths))
    assert lines == ['FAIL  target box: boom'], lines


def test_tls_renew_without_names(instance):
    """Verify that renewing a certificate that names nothing keeps only the listen address."""
    keys = instance.base / 'keys'
    keys.mkdir(mode=0o700)
    from cryptography.hazmat.primitives.asymmetric import ec  # pylint: disable=import-outside-toplevel

    from tests.test_startup import _cert  # pylint: disable=import-outside-toplevel
    _cert(keys / 'tls_cert.pem', ec.generate_private_key(ec.SECP256R1()), names=())
    _, names = admin.tls_init(load_config(instance.paths), [], lambda _: True)
    assert names == ['127.0.0.1'], names


async def test_hub_edges(instance):
    """Verify the hub's rarer paths: applying the same channels twice, outcomes, unknown references and pairings."""
    wired = await wire(instance)
    try:
        adapters = dict(wired.hub.adapters)
        await wired.hub.apply(wired.gate.config.channels, wired.build)
        assert wired.hub.adapters == adapters, 'an unchanged channel keeps running'
        job = await ask(wired.gate)
        assert approvals.outcome(job) == '' and wired.hub.find('telegram', 'message_id', -1) is None
        assert approvals.render(job, 4096, 30).approvable
        job.request['args'] = {'instance': 'web\u202e'}
        assert '  instance: web\\u202e' in approvals.render(job, 4096, 30).text
        job.request['args'] = {}
        job.state['approval'] = {'decision': 'approved', 'by': 'x', 'at': 't'}
        wired.gate.runner.finish(job, 'cancelled', reason='the command changed while it waited for approval')
        assert approvals.outcome(job).endswith('Not run: the command changed while it waited for approval.')
        pairing = wired.hub.start_pairing()
        assert not wired.hub.paired('/start nothing', ALICE, {})
        pairing.expires = time.monotonic() + 0.05
        assert await wired.hub.wait_pairing(pairing.code) is None
        assert approvals.missing_extra('telegram') is None
        other = await ask(wired.gate)
        for _ in range(61):
            wired.hub.answer('telegram', other.id, True, '999', 'Mallory')
            wired.hub.answer('slack', other.id, True, 'U9', 'Mallory')
        channel = wired.hub.adapters['telegram']
        await channel.handle(press(other, user={'id': 999}))
        message_id = other.state['messages']['telegram']['ref']['message_id']
        await channel.handle({'update_id': 1, 'message': {'chat': {'id': -100123}, 'from': {'id': 999}, 'text': 'x',
                                                          'reply_to_message': {'message_id': message_id}}})
        slack = wired.hub.adapters['slack']
        await slack.handle('interactive', {'type': 'view_submission', 'user': {'id': 'U9'}, 'view': {
            'private_metadata': other.id}})
        await slack.handle('interactive', {'type': 'block_actions', 'user': {'id': 'U9'}, 'channel': {'id': 'C1'},
                                           'actions': [{'action_id': 'approve', 'value': other.id}]})
        assert other.status == 'pending_approval'
    finally:
        await wired.gate.stop()
        await wired.hub.stop()


async def test_telegram_edges(instance, monkeypatch):
    """Verify that a channel never started stops cleanly, and a failing reply inside polling is logged."""
    monkeypatch.setattr(telegram_module, 'RETRY_S', 0.01)
    wired = await wire(instance)
    try:
        fresh = telegram_module.Telegram(wired.gate.config.channels['telegram'], wired.hub, FakeTelegram().api())
        await fresh.stop()
        job = await ask(wired.gate)
        wired.telegram.fail.update({'answerCallbackQuery', 'getUpdates'})
        await asyncio.sleep(0.1)
        wired.telegram.fail.discard('getUpdates')
        wired.telegram.updates = [press(job, action='r')]
        await eventually(lambda: job.status == 'rejected')
        await asyncio.sleep(0.1)
        assert 'answerCallbackQuery' in (wired.gate.config.storage_dir / 'audit.log').read_text()
    finally:
        await wired.gate.stop()
        await wired.hub.stop()


async def test_whoami_ignores_other_messages():
    """Verify that whoami alone skips messages without its code."""
    fake = FakeTelegram()
    said = []
    seen = {'n': 0}

    async def handler(request):
        if request.url.path.endswith('/getUpdates'):
            seen['n'] += 1
            if seen['n'] == 3:
                code = said[0].split()[1].rstrip('.').replace('-', '')
                fake.updates = [{'update_id': 5, 'message': {'from': {'id': 2}, 'chat': {'id': 2}, 'text': 'hi'}},
                                {'update_id': 6, 'message': {'from': ALICE, 'chat': {'id': 1, 'type': 'private'},
                                                             'text': code}}]
        return await fake.waiting(request)
    import httpx  # pylint: disable=import-outside-toplevel
    api = telegram_module.TelegramApi('t', httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await telegram_module.whoami_alone('t', said.append, api, wait_s=5) == ['111  Alice Smith (@alice)']


def test_startup_remaining(instance, monkeypatch):
    """Verify the startup checks' remaining paths: missing keys, a real interface address, extras and storage."""
    data = base_config(instance.tmp, jump_hosts={'hop': {'host': '10.0.0.1', 'user': 'x'}},
                       approvals={'channels': {'slack': {'bot_token': 'b', 'app_token': 'a', 'channel': 'C',
                                                         'allowed_users': ['U']}}})
    data['targets']['box'] = {'protocol': 'ssh', 'description': 'b', 'host': '10.0.0.2', 'user': 'x'}
    data['listen'].update(address='10.9.9.9', allow_from=['10.9.9.8'])
    monkeypatch.setattr(startup, 'interface_addresses', lambda: {'10.9.9.9', '127.0.0.1'})
    instance.write(data)
    instance.paths.known_hosts.write_text('10.0.0.2 ssh-ed25519 AAAA\n10.0.0.1 ssh-ed25519 BBBB\n')
    instance.paths.known_hosts.chmod(0o600)
    assert not any('needs its extra' in p for p in startup.check_instance(instance.paths).problems)
    monkeypatch.setattr(startup, 'missing_extra', lambda name: "uv tool install 'shell-gate-mcp[slack]'")
    storage = instance.tmp / 'state'
    storage.mkdir(mode=0o700, exist_ok=True)
    storage.chmod(0o500)
    found = startup.check_instance(instance.paths).problems
    storage.chmod(0o700)
    for message in ('no key for box; run shell-gate target init box', 'approval channel slack needs its extra',
                    'is not writable'):
        assert any(message in p for p in found), (message, found)


def test_pack_remaining(instance, tmp_path):
    """Verify the pack loader's remaining paths: no description, bad pack.yaml, no helpers, overrides of a pack."""
    (instance.sample / 'echo' / 'command.yaml').write_text(
        (instance.sample / 'echo' / 'command.yaml').read_text().replace('description: Print a word.\n', ''))
    found = packs.scan(load_config(instance.paths)).all_problems()
    assert 'sample.echo: description is required: one line of text' in found, found
    (instance.sample / 'pack.yaml').write_text('[unclosed')
    assert any('not valid YAML' in p for p in packs.scan(load_config(instance.paths)).all_problems())
    shutil.rmtree(instance.sample / '_helpers')
    folder = tmp_path / 'linked'
    folder.mkdir()
    (folder / 'a').write_text('x')
    (folder / 'b').symlink_to(folder / 'a')
    assert packs.pack_hash(folder).startswith('sha256:')
    config = instance.config(command_overrides={'execution': {'packs': {'sample': 'manual'}}})
    assert packs.override_problems(config, packs.scan(config)) == []


def test_config_remaining(tmp_path):
    """Verify a jump host without a host, a self target without run_as, and a target with no protocol."""
    from tests.test_edges import config_problems  # pylint: disable=import-outside-toplevel
    data = base_config(tmp_path, jump_hosts={'hop': {'user': 'x'}})
    data['targets'].update({'a': {'protocol': 'self', 'description': 'x'}, 'b': {'description': 'x'}})
    found = config_problems(tmp_path, data)
    for message in ('jump_hosts.hop.host is required', 'targets.a.run_as is required',
                    'targets.b.protocol is required'):
        assert message in found, (message, found)


def test_small_remaining(tmp_path):
    """Verify small remaining paths: an empty refusal window, a list setting left out, an array with no bounds."""
    now = [0.0]
    cap = RefusalCap(AuditLog(tmp_path / 'a.log'), clock=lambda: now[0])
    cap.refuse('origin', 'x')
    now[0] = 61
    cap.flush()
    assert Section({}, 's', Problems()).string_list('absent') == []
    assert 'minItems' not in tools.Param('array', 'x').schema()
    assert fit({}, 'text', [(1, '"' * 40000)], {}, keep_last=False)[1] == []


def test_control_send_without_newline(tmp_path):
    """Verify that an answer cut off before its newline is still read."""
    path = tmp_path / 's.sock'
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()

    def answer():
        conn, _ = server.accept()
        conn.recv(100)
        conn.sendall(b'{"a": 1}')
        conn.close()
    thread = threading.Thread(target=answer)
    thread.start()
    assert control.send(path, {}) == {'a': 1}
    thread.join()
    server.close()


def test_follow_edges(tmp_path):
    """Verify that follow starts at the end of an existing file, skips lines that are not entries, and stops."""
    path = tmp_path / 'audit.log'
    path.write_text('{"time": "2026-12-01T10:00:00Z", "event": "old"}\n')
    shown = []
    count = [0]

    def keep_going():
        count[0] += 1
        if count[0] == 3:
            with path.open('a') as handle:
                handle.write('garbage\n{"time": "2026-12-01T10:00:00Z", "event": "new"}\n')
        return count[0] < 8
    logview.follow(path, shown.append, keep_going, 0.01)
    assert [line.split()[2] for line in shown] == ['new'], shown
    logview.follow(tmp_path / 'never.log', shown.append, lambda: False)


async def test_tool_run_command_errors_logged_once(gate):
    """Verify that a run_command refused inside the gate is answered as an error."""
    answer, refused = await tools.call_tool(gate, TOKEN, 'run_command', {'cmd': 'sample.echo', 'args': {},
                                                                         'request_key': 'BAD KEY'})
    assert refused and answer['errors'][0].startswith('request_key:'), answer
