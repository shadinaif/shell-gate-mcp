"""Cases the test plan names one by one: real stops, real keys, TLS clients and the job folder on a target."""
# pylint: disable=redefined-outer-name
import asyncio
import datetime
import getpass
import ipaddress
import os
import re
import signal
import socket
import ssl
import threading
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from shell_gate import admin, channels
from shell_gate import gate as gate_module
from shell_gate import paths
from shell_gate import runner as runner_module
from shell_gate.channels import ssh_argv
from shell_gate.config import load_config
from shell_gate.server import tls_context
from tests.conftest import base_config, eventually
from tests.sshd import SSHD, Sshd

TOKEN = 'agent-vm'


def test_ssh_argv_forces_every_option(instance):
    """Verify that every SSH command carries the forced options, and a jump reaches its host with its own key."""
    data = base_config(instance.tmp, jump_hosts={'hop': {'host': '203.0.113.5', 'user': 'jumper'}})
    data['targets']['box'] = {'protocol': 'ssh', 'description': 'b', 'host': '10.0.4.17', 'port': 2222,
                              'user': 'shellgate', 'jump': 'hop'}
    instance.write(data)
    config = load_config(instance.paths)
    argv = ssh_argv(config, config.targets['box'], "ARG_INSTANCE='web; rm -rf /' true")
    for option in ('-F', 'none', 'IdentitiesOnly=yes', 'GlobalKnownHostsFile=/dev/null', 'PermitLocalCommand=no',
                   'StrictHostKeyChecking=yes', 'BatchMode=yes', 'ForwardAgent=no', 'ClearAllForwardings=yes'):
        assert option in argv, f'{option} is always there'
    proxy = [item for item in argv if item.startswith('ProxyCommand=')][0]
    assert 'jump-hop_ed25519' in proxy and 'GlobalKnownHostsFile=/dev/null' in proxy and '-F none' in proxy, proxy
    assert argv[-2:] == ['shellgate@10.0.4.17', "ARG_INSTANCE='web; rm -rf /' true"], 'the line is one argument'


@pytest.mark.skipif(not os.path.exists(SSHD), reason='no OpenSSH server on this machine')
async def test_key_from_wrong_address(instance, tmp_path, make_gate):
    """Verify that a key used from an address its from= does not name is refused."""
    sshd = Sshd(tmp_path / 'sshd')
    try:
        targets = {'box': {'protocol': 'ssh', 'description': 'b', 'host': '127.0.0.1', 'port': sshd.port,
                           'user': getpass.getuser(), 'job_dir': str(tmp_path)}}
        config = instance.config(targets=targets, target_groups={'local': ['box']}, default_target='box')
        line = re.sub(r'from="[^"]*"', 'from="10.1.1.1"', admin.target_init(config, 'box'))
        sshd.authorized.write_text(line + '\n')
        admin.pin_host_key(config, '127.0.0.1', sshd.port, lambda _: True)
        gate = await make_gate(targets=targets, target_groups={'local': ['box']}, default_target='box')
        answer = await gate.run_command(TOKEN, 'sample.echo', {'text': 'x'}, 'from-1', None, 10, 0)
        assert answer['status'] == 'failed' and 'the key was refused' in answer['reason'], answer
    finally:
        sshd.stop()


def _leaf(name, key, issuer_name, signing_key):
    now = datetime.datetime.now(datetime.UTC)
    builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
               .issuer_name(issuer_name).public_key(key.public_key()).serial_number(2)
               .not_valid_before(now - datetime.timedelta(minutes=1)).not_valid_after(now + datetime.timedelta(days=1))
               .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(name))]),
                              critical=False))
    return builder.sign(signing_key, hashes.SHA256())


def _tls_server(context):
    listener = socket.create_server(('127.0.0.1', 0))
    port = listener.getsockname()[1]

    def serve():
        with listener:
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                try:
                    with context.wrap_socket(conn, server_side=True) as tls:
                        tls.sendall(b'hello')
                except (ssl.SSLError, OSError):
                    pass
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return port, listener


def test_tls_clients(instance):
    """Verify TLS 1.3 only, and that the gate's certificate vouches for the gate alone, never another name."""
    config = load_config(instance.paths)
    admin.tls_init(config, [], lambda _: True)
    keys = instance.base / 'keys'
    context = tls_context(str(keys / 'tls_cert.pem'), str(keys / 'tls_key.pem'))
    port, listener = _tls_server(context)
    trusting = ssl.create_default_context(cafile=str(keys / 'tls_cert.pem'))
    with socket.create_connection(('127.0.0.1', port)) as raw:
        with trusting.wrap_socket(raw, server_hostname='127.0.0.1') as tls:
            assert tls.version() == 'TLSv1.3' and tls.recv(5) == b'hello', 'a trusting client connects'
    old = ssl.create_default_context(cafile=str(keys / 'tls_cert.pem'))
    old.maximum_version = ssl.TLSVersion.TLSv1_2
    with pytest.raises(ssl.SSLError), socket.create_connection(('127.0.0.1', port)) as raw:
        old.wrap_socket(raw, server_hostname='127.0.0.1')
    listener.close()
    gate_key = serialization.load_pem_private_key((keys / 'tls_key.pem').read_bytes(), None)
    gate_cert = x509.load_pem_x509_certificate((keys / 'tls_cert.pem').read_bytes())
    forged_key = ec.generate_private_key(ec.SECP256R1())
    forged = _leaf('127.0.0.2', forged_key, gate_cert.subject, gate_key)
    (instance.tmp / 'forged.pem').write_bytes(forged.public_bytes(serialization.Encoding.PEM))
    (instance.tmp / 'forged.key').write_bytes(forged_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    port, listener = _tls_server(tls_context(str(instance.tmp / 'forged.pem'), str(instance.tmp / 'forged.key')))
    with pytest.raises(ssl.SSLCertVerificationError), socket.create_connection(('127.0.0.1', port)) as raw:
        trusting.wrap_socket(raw, server_hostname='127.0.0.2')
    listener.close()


async def test_slow_first_connection(gate, instance, monkeypatch):
    """Verify that a job whose first channel opens past run_command's budget answers running with connecting."""
    monkeypatch.setattr(gate_module, 'BUDGET_S', 1.0)
    real = runner_module.channel_argv

    def slow(config, target, line, systemd):
        argv = real(config, target, line, systemd)
        return ['/bin/sh', '-c', 'sleep 2; exec "$0" "$@"', *argv] if 'SG_MODE=start' in line else argv
    monkeypatch.setattr(runner_module, 'channel_argv', slow)
    answer = await gate.run_command(TOKEN, 'sample.echo', {'text': 'late'}, 'slow-connect', None, 30, 5)
    assert answer['status'] == 'running' and answer['connecting'] is True, answer
    final = await gate.wait_job(TOKEN, answer['job_id'], 10, 5)
    assert final['status'] == 'succeeded' and 'late' in final['tail'], final
    del instance


async def test_stop_needs_kill(gate, instance):
    """Verify that a command that ignores TERM is stopped with KILL 10 seconds later, and kill_confirmed says so."""
    (instance.sample / 'slow' / 'slow.sh').write_text("trap '' TERM\necho started\nsleep 60 & wait\n")
    answer = await gate.run_command(TOKEN, 'sample.slow', {'seconds': 1}, 'kill-1', None, 1, 0)
    started = time.monotonic()
    stopped = await gate.cancel_job(TOKEN, answer['job_id'], {'by': 'test'})
    assert stopped['status'] == 'cancelled' and stopped['kill_confirmed'] is True, stopped
    assert time.monotonic() - started >= 9, 'the KILL comes 10 seconds after the TERM'


async def test_background_process_is_stopped(gate, instance):
    """Verify that a script's leftover background process is stopped when it exits, every line kept."""
    marker = instance.tmp / 'still-running'
    (instance.sample / 'fail' / 'fail.sh').write_text(
        f'echo out\necho err >&2\n(sleep 3; touch {marker}) &\nexit 3\n')
    answer = await gate.run_command(TOKEN, 'sample.fail', {}, 'bg-1', None, 10, 5)
    assert answer['status'] == 'failed' and answer['exit_code'] == 3 and answer['lines'] == 2, answer
    await asyncio.sleep(4)
    assert not marker.exists(), 'nothing a script starts outlives it'


async def test_keeper_paused_past_deadline(gate, instance):
    """Verify that a keeper paused past its deadline, as a sleeping machine pauses it, stops the job once it runs."""
    command = instance.sample / 'slow' / 'command.yaml'
    command.write_text(command.read_text().replace('timeout_s: 60', 'timeout_s: 2'))
    answer = await gate.run_command(TOKEN, 'sample.slow', {'seconds': 30}, 'pause-1', None, 0, 0)
    job = gate.store.jobs[answer['job_id']]
    await eventually(lambda: job.state.get('started'))
    keeper = int(job.state['started']['keeper'].split(':')[0])
    os.kill(keeper, signal.SIGSTOP)
    await asyncio.sleep(3)
    os.kill(keeper, signal.SIGCONT)
    final = await gate.wait_job(TOKEN, job.id, 15, 0)
    assert final['status'] == 'timed_out' and final['kill_confirmed'] is True, final


async def test_job_dir_rules(make_gate, instance, monkeypatch):
    """Verify that the default job_dir is created readable only by its user, and a job_dir a target sets never is."""
    home = instance.tmp / 'home'
    home.mkdir(mode=0o700)
    record = channels.pwd.getpwnam(getpass.getuser())
    moved = channels.pwd.struct_passwd((*record[:5], str(home), record[6]))
    monkeypatch.setattr(channels.pwd, 'getpwnam', lambda name: moved)
    default = home / '.shell-gate' / 'jobs'
    data = base_config(instance.tmp)
    del data['targets']['here']['job_dir']
    gate = await make_gate(targets=data['targets'])
    answer = await gate.run_command(TOKEN, 'sample.echo', {'text': 'x'}, 'jd-1', None, 10, 0)
    assert answer['status'] == 'succeeded' and (default.stat().st_mode & 0o077) == 0, answer
    data['targets']['here']['job_dir'] = str(instance.tmp / 'not there')
    gate = await make_gate(targets=data['targets'])
    missing = await gate.run_command(TOKEN, 'sample.echo', {'text': 'x'}, 'jd-2', None, 10, 0)
    assert missing['status'] == 'failed' and 'does not exist; create it beforehand' in missing['reason'], missing
    assert not (instance.tmp / 'not there').exists(), 'a job_dir the target sets is never created'


def test_home_never_decides_the_instance(monkeypatch, tmp_path):
    """Verify that the default files follow the user's record, not HOME, as sudo -u may leave HOME in place."""
    before = paths.default_config_path()
    monkeypatch.setenv('HOME', str(tmp_path))
    assert paths.default_config_path() == before and not str(before).startswith(str(tmp_path))


async def test_session_id_is_ignored(gate):
    """Verify that a request carrying a session id copied from another client is served on its own token alone."""
    import httpx  # pylint: disable=import-outside-toplevel

    from shell_gate import tokens  # pylint: disable=import-outside-toplevel
    from tests.test_server import HEADERS, INIT, serving  # pylint: disable=import-outside-toplevel
    token = tokens.create(gate.config.paths.tokens, 'agent-vm')
    async with serving(gate) as (url, _):
        async with httpx.AsyncClient() as client:
            answer = await client.post(url, json=INIT, headers={**HEADERS, 'Authorization': f'Bearer {token}',
                                                                'Mcp-Session-Id': 'copied-from-elsewhere'})
    assert answer.status_code == 200 and 'mcp-session-id' not in answer.headers, answer.text
