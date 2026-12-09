"""Tests for the MCP endpoint on a real socket: allow_from at accept, Origin, tokens, size, and a real MCP client."""
import asyncio
import contextlib
import dataclasses
import json
import socket

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from shell_gate import tokens
from shell_gate.audit import AuditLog, RefusalCap
from shell_gate.server import Front, allowed, listening_socket, session_manager
from shell_gate.tools import INSTRUCTIONS

INIT = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}}
HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


@contextlib.asynccontextmanager
async def serving(gate, allow=('127.0.0.1',)):
    """Serve the gate's endpoint on a free loopback port, with allow_from as given."""
    gate.config = dataclasses.replace(gate.config, listen=dataclasses.replace(gate.config.listen,
                                                                              allow_from=tuple(allow)))
    caps = RefusalCap(gate.audit)
    manager = session_manager(lambda: gate)
    front = Front(lambda: gate.config, gate.audit, caps, manager)
    sock = listening_socket('127.0.0.1', 0, lambda a: allowed(lambda: gate.config, a),
                            lambda a: caps.refuse('not_in_allow_from', a))
    port = sock.getsockname()[1]
    server_config = uvicorn.Config(front, loop='asyncio', http='h11', lifespan='off', log_level='error')
    server = uvicorn.Server(server_config)
    async with manager.run():
        task = asyncio.get_running_loop().create_task(server.serve(sockets=[sock]))
        while not server.started:
            await asyncio.sleep(0.02)
        try:
            yield f'http://127.0.0.1:{port}/mcp', caps
        finally:
            server.should_exit = True
            await task


def events(gate):
    """Every audit log entry so far."""
    return [json.loads(row) for row in (gate.config.storage_dir / 'audit.log').read_text().splitlines()]


async def test_mcp_client_end_to_end(gate):
    """Verify that a real MCP client connects with its token, gets the instructions and runs a command."""
    token = tokens.create(gate.config.paths.tokens, 'agent-vm')
    async with serving(gate) as (url, _):
        async with streamablehttp_client(url, headers={'Authorization': f'Bearer {token}'}) as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                assert init.instructions == INSTRUCTIONS, 'the instructions are sent when a client connects'
                listed = await session.list_tools()
                assert all(t.inputSchema['additionalProperties'] is False for t in listed.tools), 'schemas are closed'
                result = await session.call_tool('run_command', {'cmd': 'sample.echo', 'args': {'text': 'hi'},
                                                                 'request_key': 'e2e-echo-1'})
                assert not result.isError and result.structuredContent is None, 'one text block, nothing else'
                answer = json.loads(result.content[0].text)
                assert answer['status'] == 'succeeded' and answer['tail'] == '1  hi\n[end: line 1]', answer
                assert gate.store.jobs[answer['job_id']].token == 'agent-vm', 'the job belongs to the token name'
                refused = await session.call_tool('wait_job', {'job_id': answer['job_id'], 'wait_s': 31})
                assert refused.isError and 'wait_job wait_s must be at most 30' in refused.content[0].text


async def test_requests_refused_before_the_sdk(gate):
    """Verify that a missing, unknown or revoked token, an Origin header and GET are refused, and logged."""
    token = tokens.create(gate.config.paths.tokens, 'agent-vm')
    old = tokens.create(gate.config.paths.tokens, 'old-client')
    tokens.revoke(gate.config.paths.tokens, 'old-client')
    async with serving(gate) as (url, _):
        async with httpx.AsyncClient() as client:
            ok = await client.post(url, json=INIT, headers={**HEADERS, 'Authorization': f'Bearer {token}'})
            assert ok.status_code == 200 and 'mcp-session-id' not in ok.headers, 'no session is issued'
            missing = await client.post(url, json=INIT, headers=HEADERS)
            unknown = await client.post(url, json=INIT, headers={**HEADERS, 'Authorization': 'Bearer sg_nope'})
            revoked = await client.post(url, json=INIT, headers={**HEADERS, 'Authorization': f'Bearer {old}'})
            origin = await client.post(url, json=INIT, headers={**HEADERS, 'Authorization': f'Bearer {token}',
                                                                'Origin': 'http://evil.example'})
            get = await client.get(url, headers={'Authorization': f'Bearer {token}'})
    assert (missing.status_code, unknown.status_code, revoked.status_code) == (401, 401, 401), 'tokens are checked'
    assert origin.status_code == 403 and get.status_code == 405, 'Origin and GET are refused'
    kinds = [e.get('kind') for e in events(gate) if e['event'] == 'refused']
    assert kinds == ['missing_token', 'unknown_token', 'revoked_token', 'origin'], kinds
    log = (gate.config.storage_dir / 'audit.log').read_text()
    assert token not in log and old not in log, "no token's value is ever written"
    assert [e for e in events(gate) if e.get('kind') == 'revoked_token'][0]['token'] == 'old-client', 'by name'


async def test_request_size_limit(make_gate):
    """Verify that a body over max_request_kb is refused with a valid token, and read only after the token."""
    gate = await make_gate(limits={'max_request_kb': 1, 'max_args_kb': 1})
    token = tokens.create(gate.config.paths.tokens, 'agent-vm')
    big = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {'pad': 'x' * 2000}}
    async with serving(gate) as (url, _):
        async with httpx.AsyncClient() as client:
            too_big = await client.post(url, json=big, headers={**HEADERS, 'Authorization': f'Bearer {token}'})
            no_token = await client.post(url, json=big, headers=HEADERS)
    assert too_big.status_code == 413 and no_token.status_code == 401, (too_big.status_code, no_token.status_code)
    oversized = [e for e in events(gate) if e['event'] == 'oversized']
    assert len(oversized) == 1 and oversized[0]['token'] == 'agent-vm', oversized


async def test_allow_from_closes_at_accept(gate):
    """Verify that a connection from outside allow_from is closed before any byte is read, and logged."""
    async with serving(gate, allow=('127.0.0.2',)) as (url, caps):
        port = int(url.split(':')[2].split('/')[0])

        def connect():
            with socket.create_connection(('127.0.0.1', port), timeout=5) as conn:
                try:
                    conn.sendall(b'POST /mcp HTTP/1.1\r\nHost: x\r\n\r\n')
                    return conn.recv(100)
                except (ConnectionResetError, BrokenPipeError):
                    return b''

        assert await asyncio.to_thread(connect) == b'', 'the connection is closed with no reply'
        caps.flush()
    assert any(e.get('kind') == 'not_in_allow_from' and e['address'] == '127.0.0.1' for e in events(gate))


def test_refusal_cap(tmp_path):
    """Verify that refusals of one kind are logged one by one up to 60 a minute, then summed once a minute."""
    now = [0.0]
    log = AuditLog(tmp_path / 'audit.log')
    cap = RefusalCap(log, clock=lambda: now[0])
    for _ in range(65):
        cap.refuse('origin', '10.0.0.9')
    now[0] = 61.0
    cap.flush()
    entries = [json.loads(row) for row in (tmp_path / 'audit.log').read_text().splitlines()]
    assert len([e for e in entries if e['event'] == 'refused']) == 60, 'the first 60 are logged one by one'
    summary = [e for e in entries if e['event'] == 'refused_more']
    assert summary == [{**summary[0], 'count': 5, 'addresses': {'10.0.0.9': 5}}], summary


@pytest.mark.parametrize('address, expected', [('127.0.0.1', True), ('127.0.0.2', False), ('::ffff:127.0.0.1', True),
                                               ('not-an-ip', False)])
def test_allowed_addresses(gate, address, expected):
    """Verify that allow_from compares addresses, not text, and an IPv4-mapped address matches its IPv4 form."""
    assert allowed(lambda: gate.config, address) is expected, address
