"""Tests for the commands a person runs on the gate machine: tokens, packs, TLS, the log and the control socket."""
import asyncio
import json
import shutil

import pytest
from cryptography import x509

from shell_gate import admin, cli, packadmin, tokens
from shell_gate.audit import AuditLog
from shell_gate.config import load_config
from shell_gate.control import ControlServer, send
from shell_gate.escape import escape
from shell_gate.serve import Instance as Running
from shell_gate.startup import certificate_checks, check_instance
from shell_gate.yamlio import dump, loads
from tests.conftest import SAMPLE_REPO


def run_cli(instance, *argv, answer='y', monkeypatch=None):
    """Run one shell-gate command against the instance, answering its questions."""
    if monkeypatch is not None:
        monkeypatch.setattr('builtins.input', lambda prompt: answer)
    return cli.main(['--config', str(instance.paths.config), *argv])


def test_tokens(tmp_path):
    """Verify that a token is shown once, kept only as a hash, revoked by name, and a name in use is refused."""
    path = tmp_path / 'tokens.yaml'
    value = tokens.create(path, 'agent-vm')
    assert value.startswith('sg_') and value not in path.read_text(), 'only the hash is kept'
    assert (path.stat().st_mode & 0o077) == 0, 'the file is readable only by its owner'
    assert tokens.identify(path, value).name == 'agent-vm', 'the token is recognised'
    assert tokens.identify(path, 'sg_wrong') is None, 'an unknown token is not'
    with pytest.raises(tokens.TokenError):
        tokens.create(path, 'agent-vm')
    tokens.revoke(path, 'agent-vm')
    assert tokens.identify(path, value).revoked is not None, 'a revoked token is known by name, and refused'
    newer = tokens.create(path, 'agent-vm')
    assert tokens.identify(path, newer).revoked is None, 'the name is free again once revoked'
    with pytest.raises(tokens.TokenError):
        tokens.revoke(path, 'nobody')


def test_token_commands(instance, capsys):
    """Verify that token create prints the token once, and list never prints it."""
    assert run_cli(instance, 'token', 'create', 'agent-vm') == 0
    value = capsys.readouterr().out.strip()
    assert run_cli(instance, 'token', 'list') == 0
    listed = capsys.readouterr().out
    assert 'agent-vm' in listed and value not in listed, listed
    log = (load_config(instance.paths).storage_dir / 'audit.log').read_text()
    assert 'token_create' in log and value not in log, 'the creation is logged, never the token'


def test_pack_install_and_remove(instance, monkeypatch, capsys, tmp_path):
    """Verify that a local install is reviewed, refused for a taken name, listed, and removed in one step."""
    repo = tmp_path / 'repo'
    shutil.copytree(SAMPLE_REPO, repo)
    shutil.move(repo / 'sample', repo / 'other')
    (repo / 'other' / 'pack.yaml').write_text((repo / 'other' / 'pack.yaml').read_text().replace('sample', 'other'))
    for name in ('_helpers/words.yaml',):
        path = repo / 'other' / name
        path.write_text(path.read_text().replace('sample.', 'other.'))
    (repo / 'pack-catalog.yaml').write_text('packs: [other]\n')
    assert run_cli(instance, 'pack', 'install', f'{repo}#other', monkeypatch=monkeypatch) == 0
    out = capsys.readouterr().out
    assert 'new command      other.echo   execution: auto    (!)' in out, out
    assert '+ validator_env    SAMPLE_PROTECTED    (!)' in out and 'trusts its author with the whole gate' in out, out
    assert (instance.base / 'commands' / 'other' / 'pack.yaml').exists(), 'the pack is in place'
    assert run_cli(instance, 'pack', 'install', f'{repo}#other', monkeypatch=monkeypatch) == 1
    assert 'the name other is taken' in capsys.readouterr().err
    assert run_cli(instance, 'pack', 'list') == 0
    assert 'other  0.1.0  local:' in capsys.readouterr().out
    assert run_cli(instance, 'pack', 'remove', 'other', monkeypatch=monkeypatch) == 0
    assert not (instance.base / 'commands' / 'other').exists(), 'the folder is gone'
    assert 'other' not in (instance.base / 'commands' / 'packs.lock').read_text(), 'and its lock entry'


def test_pack_install_refusals(instance, monkeypatch, capsys, tmp_path):
    """Verify that a missing #name, an unlisted pack, git sources and a pack failing a check are refused."""
    assert run_cli(instance, 'pack', 'install', str(SAMPLE_REPO), monkeypatch=monkeypatch) == 1
    assert 'name a pack with #<name>' in capsys.readouterr().err
    assert run_cli(instance, 'pack', 'install', f'{SAMPLE_REPO}#lxd', monkeypatch=monkeypatch) == 1
    assert '#lxd is not in pack-catalog.yaml, which lists sample' in capsys.readouterr().err
    assert run_cli(instance, 'pack', 'install', 'git://example.com/y@v1#lxd', monkeypatch=monkeypatch) == 1
    assert 'only HTTPS and SSH URLs are accepted' in capsys.readouterr().err
    repo = tmp_path / 'repo'
    shutil.copytree(SAMPLE_REPO, repo)
    shutil.move(repo / 'sample', repo / 'broken')
    (repo / 'pack-catalog.yaml').write_text('packs: [broken]\n')
    assert run_cli(instance, 'pack', 'install', f'{repo}#broken', monkeypatch=monkeypatch) == 1
    assert 'must equal the folder name broken' in capsys.readouterr().err, 'every startup check runs first'
    config = instance.config(command_overrides={'execution': {'commands': {'sample.echo': 'manual'}}})
    with pytest.raises(packadmin.PackError) as caught:
        packadmin.remove(config, 'sample', lambda _: True, lambda _: None)
    assert 'Cannot remove sample: local overrides still name it.' in caught.value.problems, caught.value.problems


def test_tls_init_and_checks(instance):
    """Verify that tls init makes a leaf certificate for the listen address, which passes the startup checks."""
    config = load_config(instance.paths)
    digest, names = admin.tls_init(config, ['gate.example.com'], lambda _: True)
    assert names == ['127.0.0.1', 'gate.example.com'] and len(digest) > 60, names
    cert = x509.load_pem_x509_certificate((instance.base / 'keys' / 'tls_cert.pem').read_bytes())
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False, 'never an authority'
    assert (cert.not_valid_after_utc - cert.not_valid_before_utc).days == 825, '825 days'
    assert ((instance.base / 'keys' / 'tls_key.pem').stat().st_mode & 0o077) == 0, 'the key is owner-only'
    data = {'listen': {'address': '127.0.0.1', 'port': 1, 'allow_from': ['127.0.0.1'],
                       'tls': {'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}}}
    tls_config = instance.config(**data)
    problems, warnings = [], []
    certificate_checks(tls_config, problems, warnings)
    assert problems == [] and warnings == [], (problems, warnings)
    _, kept = admin.tls_init(config, [], lambda _: True)
    assert kept == ['127.0.0.1', 'gate.example.com'], 'renewing keeps the names'
    with pytest.raises(admin.AdminError):
        admin.tls_init(config, [], lambda _: False)


def test_tls_disabled_warning(instance):
    """Verify that TLS disabled on an address that is not loopback warns, and on loopback it does not."""
    problems, warnings = [], []
    certificate_checks(load_config(instance.paths), problems, warnings)
    assert warnings == [], 'no TLS warning on loopback'
    config = instance.config(listen={'address': '10.9.9.9', 'port': 1, 'allow_from': ['10.9.9.8'], 'tls': 'disabled'})
    certificate_checks(config, problems, warnings)
    assert warnings and 'TLS is disabled on 10.9.9.9' in warnings[0], warnings


def test_listen_address_missing(instance):
    """Verify that an address on no interface is noted for the wait, not a problem by itself."""
    instance.config(listen={'address': '10.9.9.9', 'port': 1, 'allow_from': ['10.9.9.8'], 'tls': 'disabled'})
    result = check_instance(instance.paths)
    assert result.address_missing and result.problems == [], result.problems


def test_target_keys(instance):
    """Verify that target init makes an owner-only key and prints a restricted authorized_keys line."""
    config = instance.config(targets={'box': {'protocol': 'ssh', 'description': 'A box.', 'host': '127.0.0.1',
                                              'user': 'shellgate'}}, target_groups={'local': ['box']},
                             default_target='box')
    line = admin.target_init(config, 'box')
    assert line.startswith('restrict,from="') and 'ssh-ed25519 ' in line and line.endswith('shell-gate-mcp box')
    assert ((instance.base / 'keys' / 'target-box_ed25519').stat().st_mode & 0o077) == 0, 'the key is owner-only'
    with pytest.raises(admin.AdminError):
        admin.target_init(config, 'box')
    result = check_instance(instance.paths)
    assert 'no pinned host key for box; run shell-gate target add box' in result.problems, result.problems


def test_escape():
    """Verify that control, invisible and direction-changing characters show as escapes, other text as it is."""
    assert escape('a\x1b[31mb\u202ec\u200bd') == 'a\\x1b[31mb\\u202ec\\u200bd'
    arabic = '\u0645\u0631\u062d\u0628\u0627 web-1'
    assert escape(arabic) == arabic, 'ordinary text, other scripts included, shows as it is'


def test_log_view(instance, capsys):
    """Verify that shell-gate log shows one readable line per event, filtered by job, and never changes the file."""
    config = load_config(instance.paths)
    config.storage_dir.mkdir(mode=0o700, exist_ok=True)
    log = AuditLog(config.storage_dir / 'audit.log')
    log.write('requested', job='j-000000000001', cmd='sample.echo', decision='denied', args={'t': '\x1b'})
    log.write('ended', job='j-000000000002')
    before = (config.storage_dir / 'audit.log').read_bytes()
    assert run_cli(instance, 'log', '--job', 'j-000000000001') == 0
    out = capsys.readouterr().out
    assert 'j-000000000001' in out and 'j-000000000002' not in out and '\\x1b' in out, out
    assert run_cli(instance, 'log', '--denied', '--since', '1d') == 0
    assert 'requested' in capsys.readouterr().out
    assert (config.storage_dir / 'audit.log').read_bytes() == before, 'it only reads'


def test_commands_without_server(instance, capsys):
    """Verify that the commands that reach the server say so and change nothing when it is not running."""
    for argv in (['pending'], ['jobs'], ['approve', 'j-000000000001'], ['cancel', '--all']):
        assert run_cli(instance, *argv) == 1, argv
        assert 'no shell-gate server is running' in capsys.readouterr().err, argv


def test_check_command(instance, capsys):
    """Verify that shell-gate check runs every startup check and passes on a valid instance."""
    assert run_cli(instance, 'check') == 0
    assert 'all checks passed' in capsys.readouterr().out


async def test_control_socket(gate, instance, tmp_path):
    """Verify that the control socket lists, approves and cancels jobs, and reload applies a checked copy."""
    running = Running(instance.paths, gate.config, gate.audit)
    running.gate = gate
    path = gate.config.storage_dir / 'control.sock'
    server = ControlServer(path, running.control, lambda uid: None)
    await server.start()
    try:
        waiting = await gate.run_command('agent-vm', 'sample.manual', {}, 'control-1', None, 5, 0)
        pending = await asyncio.to_thread(send, path, {'op': 'pending'})
        assert pending['lines'][0].startswith(waiting['job_id']) and 'agent-vm' in pending['lines'][0], pending
        approved = await asyncio.to_thread(send, path, {'op': 'approve', 'job': waiting['job_id'],
                                                        'sudo_user': 'alice'})
        assert approved == {'status': 'running'}, approved
        assert gate.store.jobs[waiting['job_id']].state['approval']['sudo_user'] == 'alice', 'the sudo user is kept'
        slow = await gate.run_command('agent-vm', 'sample.slow', {'seconds': 40}, 'control-2', None, 1, 0)
        cancelled = await asyncio.to_thread(send, path, {'op': 'cancel', 'all': True})
        assert any(r['job'] == slow['job_id'] and r['status'] == 'cancelled' for r in cancelled['results'])
        assert gate.store.jobs[slow['job_id']].result['reason'] == 'cancelled on the gate machine'
        data = loads(instance.paths.config.read_bytes(), 'config')
        data['listen']['allow_from'].append('127.0.0.9')
        copy = tmp_path / 'copy.yaml'
        copy.write_text(dump(data))
        reloaded = await asyncio.to_thread(send, path, {'op': 'reload', 'copy': str(copy)})
        assert reloaded['ok'] == 'applied copy.yaml' and '127.0.0.9' in gate.config.listen.allow_from, reloaded
        data['listen']['port'] = 1
        moved = tmp_path / 'moved.yaml'
        moved.write_text(dump(data))
        refused = await asyncio.to_thread(send, path, {'op': 'reload', 'copy': str(moved)})
        assert 'changes only with a restart' in refused['error'], refused
    finally:
        await server.stop()
    assert json.loads((gate.config.storage_dir / 'audit.log').read_text().splitlines()[-1])['event'] == 'reload'
