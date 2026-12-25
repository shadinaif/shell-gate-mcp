"""Tests for what runs in front of the MCP SDK: `allow_from` at accept, `Origin`, the token, the size limit, TLS."""
# pylint: disable=redefined-outer-name
import asyncio
import json
import socket
import ssl

import httpx
import pytest

from shell_gate.audit import AuditLog, RefusalCap
from shell_gate.server.front import (
    Front,
    ListenError,
    allowed,
    build_mcp,
    listening_socket,
    session_manager,
    tls_context,
)
from shell_gate.server.tokens import TokenStore
from shell_gate.server.tools import INSTRUCTIONS
from tests.helpers import audit_lines, events, free_port
from tests.unit.rigs import GateRig

ACCEPT = 'application/json, text/event-stream'


def test_allowed_compares_exact_addresses():
    """Verify that only listed addresses are allowed, an IPv4 address mapped into IPv6 included."""
    assert allowed('10.50.130.123', ['10.50.130.123']), 'a listed address is allowed'
    assert not allowed('10.50.130.124', ['10.50.130.123']), 'any other address is refused'
    assert allowed('::ffff:10.50.130.123', ['10.50.130.123']), 'a mapped IPv4 address is the same client'
    assert allowed('fd00::5', ['FD00:0::5']), 'IPv6 addresses compare as addresses, not as text'


def test_a_peer_that_is_not_an_address_is_never_allowed():
    """Verify that a peer the server cannot read as an address, such as a Unix socket's, is refused."""
    assert not allowed('unknown', ['10.50.130.123']), 'a peer that is not an address is refused'
    assert not allowed('10.50.130.123', ['not-an-address']), 'a listed entry that is not an address matches nothing'


def test_a_connection_from_outside_allow_from_is_closed_at_accept(tmp_path, clock):
    """Verify that an unlisted client is closed as soon as it is accepted, before any byte is read, and logged."""
    log = AuditLog(tmp_path / 'audit.log', clock=clock.time)
    cap = RefusalCap(log, 'connection_refused', clock=clock.time)
    port = free_port()
    listener = listening_socket('127.0.0.1', port, allow_from=lambda: ['127.0.0.2'], refused=cap)
    try:
        client = socket.create_connection(('127.0.0.1', port), timeout=2)
        client.sendall(b'\x16\x03\x01 a TLS hello that must never be read')
        with pytest.raises(ConnectionAbortedError):
            listener.accept()
        try:
            answer = client.recv(10)
        except ConnectionResetError:
            answer = b''
        assert answer == b'', 'the client sees the connection closed, with no reply of any kind'
        client.close()
        line = audit_lines(tmp_path)[-1]
        assert (line['event'], line['address']) == ('connection_refused', '127.0.0.1'), line
        assert line['reason'] == 'not in allow_from', line
    finally:
        listener.close()


def test_a_listed_connection_is_accepted(tmp_path, clock):
    """Verify that a listed client's connection is handed on, and the list is read for every connection."""
    cap = RefusalCap(AuditLog(tmp_path / 'audit.log', clock=clock.time), 'connection_refused', clock=clock.time)
    port = free_port()
    allow = ['127.0.0.1']
    listener = listening_socket('127.0.0.1', port, allow_from=lambda: allow, refused=cap)
    try:
        client = socket.create_connection(('127.0.0.1', port), timeout=2)
        conn, address = listener.accept()
        assert address[0] == '127.0.0.1', address
        conn.close()
        client.close()
        allow[:] = ['127.0.0.9']
        client = socket.create_connection(('127.0.0.1', port), timeout=2)
        with pytest.raises(ConnectionAbortedError):
            listener.accept()
        client.close()
    finally:
        listener.close()


def test_a_port_in_use_stops_startup_naming_it(tmp_path, clock):
    """Verify that a taken port is refused, naming it, and no other port is picked."""
    cap = RefusalCap(AuditLog(tmp_path / 'audit.log', clock=clock.time), 'connection_refused', clock=clock.time)
    with socket.socket() as taken:
        taken.bind(('127.0.0.1', 0))
        taken.listen()
        port = taken.getsockname()[1]
        with pytest.raises(ListenError) as caught:
            listening_socket('127.0.0.1', port, allow_from=lambda: ['127.0.0.1'], refused=cap)
    assert str(caught.value) == f'port {port} on 127.0.0.1 is already in use', str(caught.value)


def test_an_address_not_on_this_machine_stops_startup_naming_it(tmp_path, clock):
    """Verify that an address the machine does not have is refused with the system's reason, naming it."""
    cap = RefusalCap(AuditLog(tmp_path / 'audit.log', clock=clock.time), 'connection_refused', clock=clock.time)
    with pytest.raises(ListenError) as caught:
        listening_socket('192.0.2.1', free_port(), allow_from=lambda: ['127.0.0.1'], refused=cap)
    assert str(caught.value).startswith('cannot listen on 192.0.2.1 port '), str(caught.value)
    assert str(caught.value).endswith(': Cannot assign requested address'), str(caught.value)


def test_tls_is_1_3_only(tmp_path):
    """Verify that the server's TLS context refuses every version older than 1.3."""
    from shell_gate.cli.admin import tls_init  # pylint: disable=import-outside-toplevel
    cert, key = tmp_path / 'tls_cert.pem', tmp_path / 'tls_key.pem'
    tls_init(cert, key, names=['127.0.0.1'])
    context = tls_context(cert, key)
    assert context.minimum_version == ssl.TLSVersion.TLSv1_3, context.minimum_version


class Inner:
    """A stand-in for the MCP SDK, recording what reaches it."""

    def __init__(self):
        self.seen = []

    async def __call__(self, scope, receive, send):
        body = (await receive())['body']
        self.seen.append((scope.get('shell_gate.token'), len(body)))
        await send({'type': 'http.response.start', 'status': 200, 'headers': [(b'content-type', b'text/plain')]})
        await send({'type': 'http.response.body', 'body': b'ok'})


@pytest.fixture
def front(tmp_path, clock):
    """Return the front with a stand-in behind it, a token store with one valid and one revoked token."""
    tokens = TokenStore(tmp_path / 'tokens.yaml')
    revoked = tokens.create('old-vm')
    tokens.revoke('old-vm')
    valid = tokens.create('agent-vm')
    log = AuditLog(tmp_path / 'audit.log', clock=clock.time)
    inner = Inner()
    app = Front(inner, tokens=tokens, audit=log, max_request_kb=lambda: 1, clock=clock.time)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('10.50.130.123', 40000)),
                               base_url='http://10.50.130.1:8750')
    return {'client': client, 'inner': inner, 'valid': valid, 'revoked': revoked, 'path': tmp_path, 'app': app}


def auth(token):
    """Return the headers a client sends with a token."""
    return {'Authorization': f'Bearer {token}', 'Accept': ACCEPT}


async def test_a_valid_token_reaches_the_sdk_with_its_name(front):
    """Verify that a request with a valid token reaches the SDK, which learns only the token's name."""
    response = await front['client'].post('/mcp', content=b'{}', headers=auth(front['valid']))
    assert response.status_code == 200 and front['inner'].seen == [('agent-vm', 2)], front['inner'].seen


async def test_an_origin_header_is_refused_before_the_token(front):
    """Verify that a request carrying `Origin` is refused before its token is looked at, and logged."""
    headers = dict(auth(front['valid']), Origin='http://evil.example')
    response = await front['client'].post('/mcp', content=b'{}', headers=headers)
    assert response.status_code == 403 and front['inner'].seen == [], response.status_code
    assert events(front['path'], 'origin_refused')[-1]['address'] == '10.50.130.123', 'logged with its address'


@pytest.mark.parametrize(('headers', 'reason', 'name'), [
    ({}, 'missing', None),
    ({'Authorization': 'Bearer not-a-real-token'}, 'unknown', None),
    ({'Authorization': 'Basic dXNlcjpwYXNz'}, 'unknown', None),
])
async def test_a_bad_token_is_refused_and_logged_without_its_value(front, headers, reason, name):
    """Verify that a missing or unknown token is refused, logged with the address, never with its value."""
    response = await front['client'].post('/mcp', content=b'{}', headers=headers)
    assert response.status_code == 401 and front['inner'].seen == [], response.status_code
    line = events(front['path'], 'token_refused')[-1]
    assert (line['reason'], line.get('name'), line['address']) == (reason, name, '10.50.130.123'), line
    raw = (front['path'] / 'audit.log').read_text()
    assert 'not-a-real-token' not in raw and 'dXNlcjpwYXNz' not in raw, 'no token value is ever written'
    assert 'resource_metadata' not in response.headers.get('www-authenticate', ''), 'no OAuth discovery is offered'


async def test_a_revoked_token_is_logged_by_its_name(front):
    """Verify that a revoked token is refused and logged by its name, never its value."""
    response = await front['client'].post('/mcp', content=b'{}', headers=auth(front['revoked']))
    assert response.status_code == 401, response.status_code
    line = events(front['path'], 'token_refused')[-1]
    assert (line['reason'], line['name']) == ('revoked', 'old-vm'), line
    assert front['revoked'] not in (front['path'] / 'audit.log').read_text(), 'the value is never written'


async def test_no_oauth_discovery(front):
    """Verify that the server offers no OAuth discovery document."""
    response = await front['client'].get('/.well-known/oauth-protected-resource')
    assert response.status_code == 404, response.status_code


async def test_no_get_stream(front):
    """Verify that a GET, which would open a stream, is refused."""
    response = await front['client'].get('/mcp', headers=auth(front['valid']))
    assert response.status_code == 405 and front['inner'].seen == [], response.status_code


async def test_an_oversized_request_with_content_length_is_refused_unread(front):
    """Verify that a body declaring more than `max_request_kb` is refused, logged with the token's name and size."""
    response = await front['client'].post('/mcp', content=b'x' * 2000, headers=auth(front['valid']))
    assert response.status_code == 413 and front['inner'].seen == [], response.status_code
    line = events(front['path'], 'oversized')[-1]
    assert (line['token'], line['size']) == ('agent-vm', 2000), line
    assert 'xxxx' not in (front['path'] / 'audit.log').read_text(), 'the body is never logged'


async def test_an_oversized_chunked_request_is_refused_once_it_passes_the_limit(front):
    """Verify that a body with no `Content-Length` is counted as it arrives and refused once it passes the limit."""
    async def chunks():
        yield b'y' * 600
        yield b'y' * 600

    response = await front['client'].post('/mcp', content=chunks(), headers=auth(front['valid']))
    assert response.status_code == 413 and front['inner'].seen == [], response.status_code
    line = events(front['path'], 'oversized')[-1]
    assert (line['token'], line['size']) == ('agent-vm', 1200), 'refused at the chunk that passed the limit'


async def test_a_chunked_request_within_the_limit_reaches_the_server_whole(front):
    """Verify that a body with no `Content-Length` that stays within `max_request_kb` reaches the MCP server whole."""
    async def chunks():
        yield b'y' * 300
        yield b'y' * 300

    response = await front['client'].post('/mcp', content=chunks(), headers=auth(front['valid']))
    assert response.status_code == 200 and front['inner'].seen == [('agent-vm', 600)], front['inner'].seen


async def test_an_oversized_request_without_a_token_is_a_bad_token(front):
    """Verify that the size is checked only after the token, so without one the body is never read."""
    response = await front['client'].post('/mcp', content=b'x' * 5000, headers={'Accept': ACCEPT})
    assert response.status_code == 401, response.status_code
    assert events(front['path'], 'oversized') == [], 'a request without a valid token is a bad token'


async def test_a_request_just_under_the_limit_passes(front):
    """Verify that a body within the limit reaches the SDK whole."""
    response = await front['client'].post('/mcp', content=b'z' * 1000, headers=auth(front['valid']))
    assert response.status_code == 200 and front['inner'].seen == [('agent-vm', 1000)], front['inner'].seen


async def test_another_path_is_not_found(front):
    """Verify that only `/mcp` is served."""
    response = await front['client'].post('/other', content=b'{}', headers=auth(front['valid']))
    assert response.status_code == 404 and front['inner'].seen == [], response.status_code


@pytest.fixture
async def mcp_client(setup, launcher, clock, tmp_path):
    """Return a client of the real MCP server, in process, with a valid token, and the rig behind it."""
    rig = GateRig(setup, launcher, clock)
    tokens = TokenStore(setup.paths.tokens)
    token = tokens.create('agent-vm')
    manager = session_manager(build_mcp(rig.gate))
    app = Front(manager.handle_request, tokens=tokens, audit=rig.audit, max_request_kb=lambda: 1024, clock=clock.time)
    ready, finished = asyncio.Event(), asyncio.Event()

    async def hold():
        async with manager.run():
            ready.set()
            await finished.wait()

    holder = asyncio.create_task(hold())
    await ready.wait()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('127.0.0.1', 50000)),
                                 base_url='http://127.0.0.1:8750') as client:
        yield {'client': client, 'token': token, 'rig': rig, 'path': tmp_path}
    finished.set()
    await holder


async def rpc(mcp_client, method, params=None, number=1, headers=None):
    """Send one JSON-RPC request and return the response and its decoded body."""
    body = {'jsonrpc': '2.0', 'id': number, 'method': method, 'params': params or {}}
    sent = dict(auth(mcp_client['token']), **(headers or {}))
    response = await mcp_client['client'].post('/mcp', json=body, headers=sent)
    return response, response.json()


INIT = {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}


async def test_initialize_sends_the_instructions_and_no_session(mcp_client):
    """Verify that a client gets the instructions when it connects, and the server issues no `Mcp-Session-Id`."""
    response, body = await rpc(mcp_client, 'initialize', INIT)
    assert body['result']['instructions'] == INSTRUCTIONS, 'the instructions are sent word for word'
    assert 'mcp-session-id' not in response.headers, 'the server runs stateless'


async def test_tools_list_sends_each_schema_exactly(mcp_client):
    """Verify that the tools come with the layer's own schemas, closed at every level, with no output schema."""
    _, body = await rpc(mcp_client, 'tools/list')
    tools = {item['name']: item for item in body['result']['tools']}
    assert len(tools) == 10, sorted(tools)
    assert tools['wait_job']['inputSchema']['additionalProperties'] is False, tools['wait_job']['inputSchema']
    assert all('outputSchema' not in item for item in tools.values()), 'no tool declares an output schema'


async def test_a_tool_call_answers_with_one_text_block(mcp_client):
    """Verify that a call answers with one text block of compact JSON, and an error is marked `isError`."""
    _, body = await rpc(mcp_client, 'tools/call', {'name': 'list_packs', 'arguments': {}})
    content = body['result']['content']
    assert len(content) == 1 and content[0]['type'] == 'text', content
    assert json.loads(content[0]['text'])['packs'].startswith('other'), content
    assert 'structuredContent' not in body['result'] or body['result']['structuredContent'] is None, body['result']
    _, error = await rpc(mcp_client, 'tools/call', {'name': 'wait_job', 'arguments': {'job_id': 'j-1', 'wait_s': 40}},
                         number=2)
    assert error['result']['isError'] is True, error


async def test_a_session_id_from_elsewhere_is_served_on_its_token_alone(mcp_client):
    """Verify that a request carrying a session id, such as one copied from another client, is served as any other."""
    _, body = await rpc(mcp_client, 'tools/call', {'name': 'list_jobs', 'arguments': {}},
                        headers={'Mcp-Session-Id': 'copied-from-somewhere'})
    assert json.loads(body['result']['content'][0]['text']) == {'jobs': '', 'more': False}, body


async def test_an_unknown_tool_stays_a_protocol_error(mcp_client):
    """Verify that a call to a tool that does not exist is answered as an error by the SDK, not as a job."""
    _, body = await rpc(mcp_client, 'tools/call', {'name': 'shell', 'arguments': {'cmd': 'id'}})
    assert 'error' in body or body['result']['isError'] is True, body


async def test_a_lifespan_message_is_left_alone(front):
    """Verify that the front answers only HTTP requests, leaving the server's own lifespan messages unanswered."""
    assert await front['app']({'type': 'lifespan'}, None, None) is None, 'nothing is read or sent'


def asgi_request(token, more):
    """Return the scope of a POST to `/mcp` with a token, and a receive that gives `more` after an empty start."""
    scope = {'type': 'http', 'method': 'POST', 'path': '/mcp', 'client': ('10.50.130.123', 40000),
             'headers': [(b'authorization', f'Bearer {token}'.encode())]}
    messages = [{'type': 'http.request', 'body': b'{}', 'more_body': True}, *more]

    async def receive():
        return messages.pop(0)

    return scope, receive


async def test_a_client_gone_mid_body_hands_on_what_arrived(front):
    """Verify that a client disconnecting while its body is read hands the server what had arrived by then."""
    scope, receive = asgi_request(front['valid'], [{'type': 'http.disconnect'}])
    sent = []

    async def send(message):
        sent.append(message)

    await front['app'](scope, receive, send)
    assert front['inner'].seen == [('agent-vm', 2)], front['inner'].seen


async def test_the_server_hears_of_a_disconnect_after_the_body(front):
    """Verify that once the body is handed on, the server's next receive is the client's own next message."""
    heard = []

    async def listening(_scope, receive, _send):
        heard.append(await receive())
        heard.append(await receive())

    front['app'].inner = listening
    scope, receive = asgi_request(front['valid'], [{'type': 'http.request', 'body': b'', 'more_body': False},
                                                   {'type': 'http.disconnect'}])
    await front['app'](scope, receive, None)
    assert heard == [{'type': 'http.request', 'body': b'{}', 'more_body': False}, {'type': 'http.disconnect'}], heard
