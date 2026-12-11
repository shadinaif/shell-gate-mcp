"""The real server, started as `shell-gate serve`: TLS, `allow_from`, tokens, limits, reload, restart and commands."""
# pylint: disable=consider-using-with,redefined-outer-name
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time

import httpx
import pytest

from shell_gate.startup import SystemProbe
from tests.helpers import Setup, base_config, events, free_port, make_cert

pytestmark = pytest.mark.integration

ACCEPT = 'application/json, text/event-stream'
INIT = {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}


class Served:
    """An instance and its server, run as `shell-gate serve` in a process of its own, as a person runs it."""

    def __init__(self, root, **listen):
        self.root = root
        self.port = free_port()
        section = {'address': '127.0.0.1', 'port': self.port, 'allow_from': ['127.0.0.1'], 'tls': 'disabled'}
        section.update(listen)
        self.setup = Setup(root, base_config(root / 'state', listen=section))
        self.setup.install('sample', 'tough')
        self.process = None
        self.console = root / 'console.txt'
        self.token = None

    @property
    def scheme(self):
        """Return http or https, as the configuration says."""
        return 'http' if self.setup.config['listen']['tls'] == 'disabled' else 'https'

    @property
    def url(self):
        """Return the URL a client uses."""
        return f'{self.scheme}://127.0.0.1:{self.port}/mcp'

    def cli(self, *argv, env=None, stdin=''):
        """Run a `shell-gate` command on this instance, as a person on the gate machine does."""
        environ = dict(os.environ, **(env or {}))
        return subprocess.run([sys.executable, '-m', 'shell_gate', '--config', str(self.setup.paths.config), *argv],
                              capture_output=True, text=True, input=stdin, env=environ, check=False, timeout=120)

    def start(self):
        """Start the server, and wait until it listens or exits."""
        if self.token is None:
            done = self.cli('token', 'create', 'agent-vm')
            self.token = next(word for word in done.stdout.split() if len(word) >= 43)
        before = len(events(self.setup.storage, 'serving'))
        with self.console.open('a') as console:
            self.process = subprocess.Popen(
                [sys.executable, '-m', 'shell_gate', '--config', str(self.setup.paths.config), 'serve'],
                stdout=console, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                return self
            if len(events(self.setup.storage, 'serving')) > before:
                return self
            time.sleep(0.05)
        raise AssertionError(f'the server did not start: {self.console.read_text()}')  # pragma: no cover - a test fails

    def stop(self):
        """Stop the server as a service manager does."""
        if self.process is not None and self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            self.process.wait(timeout=30)
        self.process = None

    def client(self, **kwargs):
        """Return an HTTP client of the server."""
        verify = kwargs.pop('verify', False)
        if isinstance(verify, str):
            verify = ssl.create_default_context(cafile=verify)
        return httpx.Client(verify=verify, timeout=40, **kwargs)

    def rpc(self, method, params=None, token=None, headers=None, client=None):
        """Send one JSON-RPC request with a token and return the response."""
        sent = {'Authorization': f'Bearer {token or self.token}', 'Accept': ACCEPT}
        sent.update(headers or {})
        body = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}}
        with (client or self.client()) as http:
            return http.post(self.url, json=body, headers=sent)

    def tool(self, name, arguments, client=None):
        """Call a tool and return whether it was an error, and its answer."""
        result = self.rpc('tools/call', {'name': name, 'arguments': arguments}, client=client).json()['result']
        return result.get('isError', False), json.loads(result['content'][0]['text'])

    def output(self):
        """Return everything the server printed."""
        return self.console.read_text() if self.console.exists() else ''


@pytest.fixture
def served(tmp_path):
    """Return an instance whose server runs, on 127.0.0.1 without TLS."""
    server = Served(tmp_path / 'one').start()
    yield server
    server.stop()


def tls_served(tmp_path, names=('127.0.0.1',)):
    """Return an instance with a certificate from `tls init`, its server not yet started."""
    server = Served(tmp_path / 'tls')
    done = server.cli('tls', 'init', *[arg for name in names[1:] for arg in ('--name', name)])
    assert done.returncode == 0, done.stderr
    server.setup.change(listen=dict(server.setup.config['listen'],
                                    tls={'cert': 'keys/tls_cert.pem', 'key': 'keys/tls_key.pem'}))
    return server


def handshake(port, cafile, name='127.0.0.1', version=None):
    """Open a TLS connection checking the certificate strictly, as Python's default context does, and return it."""
    context = ssl.create_default_context(cafile=str(cafile))
    if version is not None:
        context.minimum_version = version
        context.maximum_version = version
    raw = socket.create_connection(('127.0.0.1', port), timeout=10)
    return context.wrap_socket(raw, server_hostname=name)


def test_a_strict_client_accepts_the_certificate_tls_init_makes(tmp_path):
    """Verify that Python's default `ssl` context accepts the gate's certificate, for its address and its names."""
    server = tls_served(tmp_path, names=('127.0.0.1', 'gate.test')).start()
    try:
        for name in ('127.0.0.1', 'gate.test'):
            with handshake(server.port, server.setup.paths.tls_cert, name) as connection:
                assert connection.version() == 'TLSv1.3', connection.version()
        with pytest.raises(ssl.SSLCertVerificationError):
            handshake(server.port, server.setup.paths.tls_cert, 'other.test')
        response = server.rpc('initialize', INIT, client=server.client(verify=str(server.setup.paths.tls_cert)))
        assert response.status_code == 200, response.text
    finally:
        server.stop()


def test_a_client_offering_only_tls_1_2_is_refused(tmp_path):
    """Verify that the layer refuses anything older than TLS 1.3 during the handshake."""
    server = tls_served(tmp_path).start()
    try:
        with pytest.raises(ssl.SSLError):
            handshake(server.port, server.setup.paths.tls_cert, version=ssl.TLSVersion.TLSv1_2)
    finally:
        server.stop()


def test_the_certificate_signs_nothing_else(tmp_path):
    """Verify that a certificate for another name signed with `tls_key.pem` is refused by a client trusting the gate."""
    # pylint: disable=import-outside-toplevel
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.x509.oid import NameOID

    server = tls_served(tmp_path)
    gate_cert = x509.load_pem_x509_certificate(server.setup.paths.tls_cert.read_bytes())
    gate_key = serialization.load_pem_private_key(server.setup.paths.tls_key.read_bytes(), password=None)
    now = datetime.datetime.now(datetime.timezone.utc)
    forged = (x509.CertificateBuilder()
              .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'bank.test')]))
              .issuer_name(gate_cert.subject).public_key(gate_key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now)
              .not_valid_after(now + datetime.timedelta(days=30))
              .add_extension(x509.SubjectAlternativeName([x509.DNSName('bank.test')]), critical=False)
              .sign(gate_key, hashes.SHA256()))
    forged_path = tmp_path / 'forged.pem'
    forged_path.write_bytes(forged.public_bytes(serialization.Encoding.PEM))
    context = ssl.create_default_context(cafile=str(server.setup.paths.tls_cert))
    listener = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    listener.load_cert_chain(str(forged_path), str(server.setup.paths.tls_key))
    with socket.socket() as plain:
        plain.bind(('127.0.0.1', 0))
        plain.listen()

        def serve_once():
            conn, _ = plain.accept()
            try:
                listener.wrap_socket(conn, server_side=True).close()
            except (ssl.SSLError, OSError):
                conn.close()

        thread = threading.Thread(target=serve_once, daemon=True)
        thread.start()
        with pytest.raises(ssl.SSLCertVerificationError):
            context.wrap_socket(socket.create_connection(plain.getsockname(), timeout=5), server_hostname='bank.test')
        thread.join(5)


def test_a_node_client_trusting_the_certificate_accepts_it(tmp_path):
    """Verify that a client built on Node.js, trusting the certificate through `NODE_EXTRA_CA_CERTS`, accepts it."""
    node = shutil.which('node')
    if node is None:  # pragma: no cover - node is on every CI runner; a machine without it cannot run this check
        pytest.skip('node is not installed')
    server = tls_served(tmp_path).start()
    try:
        script = ("require('https').get('https://127.0.0.1:%d/mcp', r => { console.log(r.statusCode); })"
                  ".on('error', e => { console.log('error', e.code); process.exit(1); });" % server.port)
        done = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=30, check=False,
                              env=dict(os.environ, NODE_EXTRA_CA_CERTS=str(server.setup.paths.tls_cert)))
        assert done.returncode == 0 and done.stdout.strip() == '401', (done.stdout, done.stderr)
    finally:
        server.stop()


def openssl_cert(server, *extra):
    """Make a certificate by hand with `openssl req -x509`, as a person might, in place of the one `tls init` made."""
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                    '-keyout', str(server.setup.paths.tls_key), '-out', str(server.setup.paths.tls_cert),
                    '-days', '30', '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', *extra],
                   check=True, capture_output=True)
    server.setup.paths.tls_key.chmod(0o600)


AUTHORITY = ('the TLS certificate is an authority: a copy of its key could sign a certificate for any site its '
             'clients visit; tls init makes one that cannot')


def test_a_hand_made_authority_warns_and_is_still_served(tmp_path):
    """Verify that a certificate made with OpenSSL's defaults, an authority, warns at startup and is still served."""
    server = tls_served(tmp_path)
    openssl_cert(server)
    server.start()
    try:
        assert AUTHORITY in server.output(), server.output()
        assert any(line['text'] == AUTHORITY for line in events(server.setup.storage, 'warning')), 'logged'
        with handshake(server.port, server.setup.paths.tls_cert):
            pass
    finally:
        server.stop()


def test_a_hand_made_leaf_gives_no_warning(tmp_path):
    """Verify that a leaf made by hand gives no warning about signing."""
    server = tls_served(tmp_path)
    openssl_cert(server, '-addext', 'basicConstraints=critical,CA:FALSE', '-addext',
                 'keyUsage=critical,digitalSignature', '-addext', 'extendedKeyUsage=serverAuth')
    server.start()
    try:
        assert AUTHORITY not in server.output(), server.output()
    finally:
        server.stop()


def test_an_expired_certificate_stops_startup(tmp_path):
    """Verify that startup refuses an expired certificate, naming `tls init`."""
    server = tls_served(tmp_path)
    make_cert(server.setup.paths.tls_cert, server.setup.paths.tls_key, ['127.0.0.1'], days_old=900)
    server.start()
    assert server.process.wait(timeout=30) != 0, 'startup must refuse'
    assert 'has expired' in server.output() and 'shell-gate tls init' in server.output(), server.output()


def test_reload_serves_a_renewed_certificate_with_no_restart(tmp_path):
    """Verify that after `tls init` renews the certificate, `reload` serves it to the next connection, while an
    open connection carries on, and a job waiting for approval keeps waiting."""
    server = tls_served(tmp_path).start()
    try:
        _, pending = server.tool('run_command', {'cmd': 'sample.manual', 'args': {}, 'request_key': 'wait-0001'},
                                 client=server.client(verify=str(server.setup.paths.tls_cert)))
        old_cert = server.setup.paths.tls_cert.read_bytes()
        open_before = handshake(server.port, server.setup.paths.tls_cert)
        before = open_before.getpeercert(binary_form=True)
        assert server.cli('tls', 'init', stdin='y\n').returncode == 0
        done = server.cli('reload')
        assert done.returncode == 0, done.stderr
        with handshake(server.port, server.setup.paths.tls_cert) as fresh:
            assert fresh.getpeercert(binary_form=True) != before, 'the next connection gets the new certificate'
        request = (f'POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {server.token}\r\n'
                   f'Accept: {ACCEPT}\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{{}}')
        open_before.sendall(request.encode())
        assert open_before.recv(64).startswith(b'HTTP/1.1'), 'the connection opened before the reload carries on'
        open_before.close()
        assert old_cert != server.setup.paths.tls_cert.read_bytes(), 'the certificate was renewed'
        _, waited = server.tool('wait_job', {'job_id': pending['job_id'], 'wait_s': 0},
                                client=server.client(verify=str(server.setup.paths.tls_cert)))
        assert waited['status'] == 'pending_approval', 'a waiting job keeps waiting'
    finally:
        server.stop()


def test_reload_refuses_a_renewed_certificate_that_fails_a_check(tmp_path):
    """Verify that a renewed certificate that no longer names the listen address is refused by `reload`."""
    server = tls_served(tmp_path).start()
    try:
        with handshake(server.port, server.setup.paths.tls_cert) as connection:
            served_before = connection.getpeercert(binary_form=True)
        backup = server.setup.paths.tls_cert.read_bytes(), server.setup.paths.tls_key.read_bytes()
        make_cert(server.setup.paths.tls_cert, server.setup.paths.tls_key, ['gate.test'])
        done = server.cli('reload')
        assert done.returncode == 1 and 'does not name 127.0.0.1' in done.stderr, done.stderr
        server.setup.paths.tls_cert.write_bytes(backup[0])
        server.setup.paths.tls_key.write_bytes(backup[1])
        with handshake(server.port, server.setup.paths.tls_cert) as connection:
            assert connection.getpeercert(binary_form=True) == served_before, 'nothing changed'
    finally:
        server.stop()


def test_a_connection_from_outside_allow_from_is_closed_before_tls(tmp_path):
    """Verify that an unlisted client is closed before any TLS reply and logged, and a reload lets it in."""
    server = tls_served(tmp_path)
    server.setup.change(listen=dict(server.setup.config['listen'], allow_from=['127.0.0.2']))
    server.start()
    try:
        with pytest.raises((ssl.SSLError, ConnectionError, OSError)):
            handshake(server.port, server.setup.paths.tls_cert)
        refused = events(server.setup.storage, 'connection_refused')
        assert refused and refused[-1]['address'] == '127.0.0.1', refused
        server.setup.change(listen=dict(server.setup.config['listen'], allow_from=['127.0.0.1']))
        assert server.cli('reload').returncode == 0
        with handshake(server.port, server.setup.paths.tls_cert) as connection:
            assert connection.version() == 'TLSv1.3', 'an added address is let in with no restart'
    finally:
        server.stop()


def test_reload_applies_allow_from_and_refuses_other_listen_changes(served):
    """Verify that a removed address is refused from its next request, and a change to the port takes a restart."""
    _, pending = served.tool('run_command', {'cmd': 'sample.manual', 'args': {}, 'request_key': 'wait-0001'})
    served.setup.change(listen=dict(served.setup.config['listen'], allow_from=['127.0.0.9']))
    assert served.cli('reload').returncode == 0
    with pytest.raises(httpx.TransportError):
        served.rpc('tools/list')
    served.setup.change(listen=dict(served.setup.config['listen'], allow_from=['127.0.0.1']))
    assert served.cli('reload').returncode == 0
    assert served.rpc('tools/list').status_code == 200, 'let in again'
    _, waited = served.tool('wait_job', {'job_id': pending['job_id'], 'wait_s': 0})
    assert waited['status'] == 'pending_approval', 'the waiting job kept waiting through both reloads'
    served.setup.change(listen=dict(served.setup.config['listen'], port=free_port()))
    done = served.cli('reload')
    assert done.returncode == 1 and 'listen.port' in done.stderr and 'restart' in done.stderr, done.stderr


def test_unknown_and_revoked_tokens_are_refused_without_their_values(served):
    """Verify that neither an unknown nor a revoked token's value appears in the audit log or the console."""
    unknown = 'x' * 43
    assert served.rpc('tools/list', token=unknown).status_code == 401
    old = served.token
    assert served.cli('token', 'revoke', 'agent-vm').returncode == 0
    assert served.rpc('tools/list', token=old).status_code == 401, 'a revoked token is refused at once'
    log = (served.setup.storage / 'audit.log').read_text()
    for value in (unknown, old):
        assert value not in log and value not in served.output(), 'no token value is ever written'
    revoked = [line for line in events(served.setup.storage, 'token_refused') if line['reason'] == 'revoked']
    assert revoked and revoked[-1]['name'] == 'agent-vm', 'the revoked one is logged by its name'


def test_an_oversized_request_is_refused(served):
    """Verify that a request over `max_request_kb` with a valid token is refused, with and without `Content-Length`."""
    served.setup.change(limits={'max_request_kb': 1, 'max_args_kb': 1})
    served.stop()
    served.start()
    headers = {'Authorization': f'Bearer {served.token}', 'Accept': ACCEPT, 'Content-Type': 'application/json'}
    with served.client() as http:
        assert http.post(served.url, content=b'{' + b' ' * 4000 + b'}', headers=headers).status_code == 413

        def chunks():
            yield b'{'
            for _ in range(40):
                yield b' ' * 100
            yield b'}'

        assert http.post(served.url, content=chunks(), headers=headers).status_code == 413
        no_token = {'Accept': ACCEPT, 'Content-Type': 'application/json'}
        assert http.post(served.url, content=b' ' * 4000, headers=no_token).status_code == 401
    sizes = events(served.setup.storage, 'oversized')
    assert len(sizes) == 2 and all(line['token'] == 'agent-vm' for line in sizes), sizes


def test_no_session_and_no_get_stream(served):
    """Verify that the server issues no `Mcp-Session-Id`, offers no GET stream, and serves a copied session id."""
    response = served.rpc('initialize', INIT)
    assert response.status_code == 200 and 'mcp-session-id' not in response.headers, response.headers
    with served.client() as http:
        get = http.get(served.url, headers={'Authorization': f'Bearer {served.token}', 'Accept': 'text/event-stream'})
    assert get.status_code == 405, get.status_code
    copied = served.rpc('tools/list', headers={'Mcp-Session-Id': 'from-another-client'})
    assert copied.status_code == 200 and len(copied.json()['result']['tools']) == 10, copied.text


def test_the_gate_machine_commands_through_control_sock(served):
    """Verify `pending`, `approve`, `jobs` and `cancel` through the real socket, each logged with the `SUDO_USER`."""
    _, pending = served.tool('run_command', {'cmd': 'sample.manual', 'args': {}, 'request_key': 'manual-0001'})
    shown = served.cli('pending')
    assert shown.returncode == 0 and pending['job_id'] in shown.stdout and 'agent-vm' in shown.stdout, shown
    done = served.cli('approve', pending['job_id'], env={'SUDO_USER': 'alice'})
    assert done.returncode == 0, done.stderr
    approved = events(served.setup.storage, 'approved')[-1]
    assert approved['sudo_user'] == 'alice' and approved['where'] == 'the gate machine', approved
    _, slow = served.tool('run_command', {'cmd': 'tough.sleeper', 'args': {'seconds': 300}, 'request_key': 'slow-0001',
                                          'wait_s': 0})
    listed = served.cli('jobs')
    assert slow['job_id'] in listed.stdout and 'running' in listed.stdout, listed.stdout
    cancelled = served.cli('cancel', '--all', env={'SUDO_USER': 'bob'})
    assert cancelled.returncode == 0 and 'cancelled' in cancelled.stdout, cancelled
    _, final = served.tool('wait_job', {'job_id': slow['job_id'], 'wait_s': 0})
    assert (final['status'], final['reason'], final['kill_confirmed']) == (
        'cancelled', 'cancelled on the gate machine', True), final
    assert events(served.setup.storage, 'cancelled')[-1]['sudo_user'] == 'bob', 'logged with the person'


def test_commands_say_when_no_server_runs(served):
    """Verify that the commands that need the server say it is not running, and change nothing."""
    served.stop()
    done = served.cli('pending')
    assert done.returncode == 1 and 'the server is not running' in done.stderr, done


@pytest.mark.parametrize('number', [signal.SIGTERM, signal.SIGINT])
def test_a_stop_closes_down_cleanly(served, number):
    """Verify that `TERM` from a service manager, or `INT` from a terminal, closes down, logs it and exits with 0."""
    process = served.process
    process.send_signal(number)
    assert process.wait(timeout=30) == 0, served.output()
    served.process = None
    assert events(served.setup.storage, 'stopped'), 'the stop is logged'
    assert not (served.setup.storage / 'control.sock').exists(), 'the control socket is removed'


def test_a_restart_follows_running_jobs_and_cancels_waiting_ones(served):
    """Verify that after a restart, a running job is followed on and a waiting one ends as `the server restarted`."""
    _, running = served.tool('run_command', {'cmd': 'tough.ticker', 'args': {'count': 30, 'pause': '0.1'},
                                             'request_key': 'ticker-0001', 'wait_s': 0})
    _, waiting = served.tool('run_command', {'cmd': 'sample.manual', 'args': {}, 'request_key': 'manual-0001'})
    time.sleep(0.5)
    served.stop()
    served.start()
    _, final = served.tool('wait_job', {'job_id': running['job_id'], 'wait_s': 20})
    assert final['status'] == 'succeeded' and final['lines'] == 30, final
    _, gone = served.tool('wait_job', {'job_id': waiting['job_id'], 'wait_s': 0})
    assert (gone['status'], gone['reason']) == ('cancelled', 'the server restarted'), gone


def test_two_instances_on_one_machine(tmp_path):
    """Verify that every command given `--config` works on that instance's files and server."""
    first = Served(tmp_path / 'first').start()
    second = Served(tmp_path / 'second').start()
    try:
        _, job = first.tool('run_command', {'cmd': 'sample.manual', 'args': {}, 'request_key': 'manual-0001'})
        assert job['job_id'] in first.cli('pending').stdout, 'the first instance holds the job'
        assert job['job_id'] not in second.cli('pending').stdout, 'the second does not'
        assert second.cli('token', 'create', 'only-second').returncode == 0
        assert 'only-second' in second.cli('token', 'list').stdout and 'only-second' not in first.cli(
            'token', 'list').stdout, 'each instance has its own tokens'
    finally:
        first.stop()
        second.stop()


def test_a_second_server_on_the_same_storage_stops_at_once(served, tmp_path):
    """Verify that a running server locks its storage folder, and a second one on it stops at once."""
    second = Served(tmp_path / 'clash')
    second.setup.change(storage={'dir': str(served.setup.storage)})
    second.start()
    assert second.process.wait(timeout=30) != 0, 'the second server must stop'
    assert f'another shell-gate server is using {served.setup.storage}' in second.output(), second.output()


def test_tls_disabled_warnings_by_address(tmp_path):
    """Verify the warning for TLS disabled on a network address, and none of it on loopback."""
    lan = sorted(address for address in SystemProbe().interface_addresses()
                 if ':' not in address and not address.startswith('127.'))
    if not lan:  # pragma: no cover - every CI runner has a network address; a machine with none cannot run this
        pytest.skip('this machine has no network address')
    server = Served(tmp_path / 'lan', address=lan[0], allow_from=['127.0.0.1']).start()
    try:
        assert f'TLS is disabled on {lan[0]}' in server.output(), server.output()
    finally:
        server.stop()
    loopback = Served(tmp_path / 'loop').start()
    try:
        assert 'TLS is disabled' not in loopback.output() and 'development and testing' in loopback.output()
    finally:
        loopback.stop()
    assert '127.0.0.2' not in SystemProbe().interface_addresses(), 'no interface lists 127.0.0.2, so it is refused'
