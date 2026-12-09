"""Tests for `shell-gate serve` run in the test's own process, and the commands that reach it."""
# pylint: disable=redefined-outer-name
import asyncio
import contextlib
import json
import ssl

import httpx
import pytest

from shell_gate import admin, cli
from shell_gate import serve as serve_module
from shell_gate import tokens
from shell_gate.config import load_config
from shell_gate.serve import build_channel, lock_storage, serve
from tests.conftest import base_config

HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


@contextlib.asynccontextmanager
async def running(instance):
    """Run the server until the block ends; yield the server and its instance."""
    ready = asyncio.Event()
    holder = {}

    def started(server, inst):
        holder.update(server=server, instance=inst)
        ready.set()

    task = asyncio.get_running_loop().create_task(serve(instance.paths, started))
    await asyncio.wait_for(ready.wait(), 30)
    while not holder['server'].started:
        await asyncio.sleep(0.02)
    try:
        yield holder['server'], holder['instance']
    finally:
        holder['server'].should_exit = True
        assert await task == 0, 'the server stops cleanly'


def cli_run(instance, *argv):
    """Run one shell-gate command in a thread, as a person on the gate machine would."""
    return asyncio.to_thread(cli.main, ['--config', str(instance.paths.config), *argv])


def call(method='tools/call', **params):
    """One JSON-RPC request body."""
    return {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}


async def test_serve_with_tls_and_commands(instance, capsys, monkeypatch):
    """Verify that the server serves TLS 1.3, the commands on the gate machine reach it, and reload applies."""
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    config = load_config(instance.paths)
    admin.tls_init(config, [], lambda _: True)
    data = base_config(instance.tmp)
    data['listen']['tls'] = {'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}
    instance.write(data)
    token = tokens.create(instance.paths.tokens, 'agent-vm')
    url = f"https://127.0.0.1:{data['listen']['port']}/mcp"
    context = ssl.create_default_context(cafile=str(instance.base / 'keys' / 'tls_cert.pem'))
    async with running(instance) as (_, inst):
        async with httpx.AsyncClient(verify=context) as client:
            answer = await client.post(url, headers={**HEADERS, 'Authorization': f'Bearer {token}'}, json=call(
                name='run_command', arguments={'cmd': 'sample.manual', 'args': {}, 'request_key': 'srv-1'}))
            assert answer.status_code == 200, answer.text
            job_id = json.loads(answer.json()['result']['content'][0]['text'])['job_id']
        assert await cli_run(instance, 'pending') == 0 and job_id in capsys.readouterr().out
        assert await cli_run(instance, 'jobs') == 0 and 'pending_approval' in capsys.readouterr().out
        assert await cli_run(instance, 'reject', job_id, '--reason', 'no') == 0
        assert f'{job_id}: rejected' in capsys.readouterr().out
        assert await cli_run(instance, 'approve', job_id) == 1, 'a decided job is never decided again'
        assert await cli_run(instance, 'cancel', 'j-000000000000') == 0
        assert 'no such job' in capsys.readouterr().out
        data['listen']['allow_from'] = ['127.0.0.1', '127.0.0.5']
        instance.write(data)
        assert await cli_run(instance, 'reload') == 0, capsys.readouterr().err
        assert '127.0.0.5' in inst.gate.config.listen.allow_from, 'allow_from applies with no restart'
        admin.tls_init(load_config(instance.paths), [], lambda _: True)
        assert await cli_run(instance, 'reload') == 0, 'a renewed certificate is served with no restart'
        data['listen']['port'] += 1
        instance.write(data)
        assert await cli_run(instance, 'reload') == 1 and 'changes only with a restart' in capsys.readouterr().err
        data['colour'] = 'blue'
        instance.write(data)
        assert await cli_run(instance, 'reload') == 1 and 'nothing changed' in capsys.readouterr().err
        assert await inst.control({'op': 'nope'}) == {'error': "unknown request 'nope'"}
        missing = await inst.reload(instance.tmp / 'gone.yaml', {})
        assert 'cannot be read' in missing['error'], missing
    log = (instance.tmp / 'state' / 'audit.log').read_text()
    assert '"event": "started"' in log and '"event": "stopped"' in log and '"event": "reload"' in log


async def test_serve_refusals(instance, capsys, monkeypatch):
    """Verify that startup refuses on a problem, a held lock and a port in use, each with its reason."""
    data = base_config(instance.tmp, colour='blue')
    instance.write(data)
    assert await serve(instance.paths) == 1 and 'colour is not a known field' in capsys.readouterr().err
    data = base_config(instance.tmp)
    instance.write(data)
    storage = load_config(instance.paths).storage_dir
    storage.mkdir(mode=0o700, exist_ok=True)
    held = lock_storage(storage)
    assert await serve(instance.paths) == 1 and 'another shell-gate server is using' in capsys.readouterr().err
    held.close()
    async with running(instance):
        instance.paths.config.write_text(instance.paths.config.read_text())
        assert await serve(instance.paths) == 1, 'a second server on the same storage stops at once'
    other = base_config(instance.tmp)
    other['listen']['port'] = data['listen']['port']
    with __import__('socket').socket() as blocker:
        blocker.bind(('127.0.0.1', data['listen']['port']))
        blocker.listen()
        assert await serve(instance.paths) == 1 and f"port {data['listen']['port']}" in capsys.readouterr().err
    del monkeypatch


async def test_address_wait(instance, capsys, monkeypatch):
    """Verify that startup waits for a listen address that is not there yet, and refuses when it never comes."""
    data = base_config(instance.tmp)
    data['listen'].update(address='10.9.9.9', allow_from=['10.9.9.8'], address_wait_min=1)
    instance.write(data)
    monkeypatch.setattr(serve_module, 'ADDRESS_LOOK_S', 0.01)
    config = load_config(instance.paths)
    log = serve_module.AuditLog(instance.tmp / 'a.log')
    wait = serve_module._wait_for_address  # pylint: disable=protected-access
    assert not await wait(config, log, iter(range(0, 10**6, 30)).__next__)
    assert 'did not appear within 1 minutes' in capsys.readouterr().err
    seen = iter([set(), {'10.9.9.9'}])
    monkeypatch.setattr(serve_module, 'interface_addresses', lambda: next(seen))
    assert await wait(config, log)
    assert 'appeared; starting' in capsys.readouterr().err

    async def never(*args):
        del args
        return False
    monkeypatch.setattr(serve_module, '_wait_for_address', never)
    assert await serve(instance.paths) == 1, 'startup refuses when the address never comes'


async def test_housekeeping(instance, monkeypatch):
    """Verify that housekeeping writes the counts due and cleans up old job folders once a day."""
    monkeypatch.setattr(serve_module, 'HOUSEKEEPING_S', 0.01)
    monkeypatch.setattr(serve_module, 'CLEAN_UP_S', -1)
    async with running(instance) as (_, inst):
        await asyncio.sleep(0.2)
        del inst
    log = (load_config(instance.paths).storage_dir / 'audit.log').read_text()
    assert log.count('"event": "clean_up"') >= 2, 'clean-up ran at start and again'


async def test_build_channel(instance):
    """Verify that each listed channel gets its own adapter."""
    config = instance.config(approvals={'channels': {
        'telegram': {'bot_token': '1:x', 'chat_id': 1, 'allowed_users': [1]},
        'slack': {'bot_token': 'b', 'app_token': 'a', 'channel': 'C', 'allowed_users': ['U']}}})
    hub = serve_module.Hub(lambda: None, None)
    assert {build_channel(ch, hub).name for ch in config.channels.values()} == {'telegram', 'slack'}


@pytest.mark.parametrize('argv, code, message', [
    (['token', 'create'], 2, 'give the token name'),
    (['pack', 'install'], 2, 'give <repository>'),
    (['cancel'], 2, 'give a job id, or --all'),
    (['token', 'revoke', 'nobody'], 1, 'no token in use is named nobody'),
    (['target', 'init', 'here'], 1, 'is not an SSH target'),
    (['jump', 'init', 'nowhere'], 1, 'is not a jump host'),
    (['log', '--since', 'soon'], 1, '--since takes a number'),
])
def test_cli_refusals(instance, capsys, argv, code, message):
    """Verify that a command given wrong arguments says what is missing, with the matching exit code."""
    assert cli.main(['--config', str(instance.paths.config), *argv]) == code
    assert message in capsys.readouterr().err


def test_cli_broken_config_and_platform(instance, capsys, monkeypatch):
    """Verify that a broken configuration lists its problems, and an unsupported system is refused first."""
    instance.paths.config.write_text('colour: blue\n')
    assert cli.main(['--config', str(instance.paths.config), 'pending']) == 1
    assert 'colour is not a known field' in capsys.readouterr().err
    monkeypatch.setattr(cli, 'platform_problem', lambda: 'shell-gate supports Linux and macOS only')
    assert cli.main(['pending']) == 1 and 'Linux and macOS only' in capsys.readouterr().err


def test_cli_keyboard_interrupt(instance, monkeypatch):
    """Verify that a command stopped with Ctrl-C exits with 130."""
    def interrupted(context, args):
        raise KeyboardInterrupt
    parser = cli.parser()
    commands = parser._subparsers._group_actions[0].choices  # pylint: disable=protected-access
    commands['pending'].set_defaults(handler=interrupted)
    monkeypatch.setattr(cli, 'parser', lambda: parser)
    assert cli.main(['--config', str(instance.paths.config), 'pending']) == 130


def test_cli_admin_commands(instance, capsys, monkeypatch):
    """Verify that tls init, target init, jump init and serve's command line work from the shell."""
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    data = base_config(instance.tmp, jump_hosts={'hop': {'host': '127.0.0.1', 'user': 'x'}})
    data['targets']['box'] = {'protocol': 'ssh', 'description': 'A box.', 'host': '127.0.0.1', 'user': 'x'}
    instance.write(data)
    argv = ['--config', str(instance.paths.config)]
    assert cli.main([*argv, 'tls', 'init', '--name', 'gate.example.com']) == 0
    assert 'gate.example.com' in capsys.readouterr().out
    assert cli.main([*argv, 'target', 'init', 'box']) == 0 and 'restrict,from=' in capsys.readouterr().out
    assert cli.main([*argv, 'jump', 'init', 'hop']) == 0 and 'command="false"' in capsys.readouterr().out
    assert cli.main([*argv, 'check']) == 1, 'box and hop have no pinned host key yet'
    out = capsys.readouterr().out
    assert 'problem: no pinned host key for box' in out and 'problems' in out, out
    monkeypatch.setattr(cli, 'serve', lambda paths: asyncio.sleep(0, result=7))
    assert cli.main([*argv, 'serve']) == 7
