"""Tests for `control.sock`, through which the commands on the gate machine reach the running server."""
import asyncio
import os
import socket
import stat

import pytest

from shell_gate.audit import AuditLog
from shell_gate.server.control import ControlServer, NotRunning, peer_uid, send
from tests.helpers import events


async def echo(request):
    """Answer a request with what it held."""
    return {'echo': request}


async def call(path, request):
    """Send a request from a thread, as the separate `shell-gate` process does."""
    return await asyncio.to_thread(send, path, request, 5)


async def test_a_request_from_the_servers_own_user(tmp_path):
    """Verify that a request from the server's own user reaches the handler, and the socket is owner-only."""
    path = tmp_path / 'control.sock'
    server = ControlServer(path, echo, audit=AuditLog(tmp_path / 'audit.log'))
    await server.start()
    try:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, oct(path.stat().st_mode)
        answer = await call(path, {'op': 'pending', 'sudo_user': 'alice'})
        assert answer == {'echo': {'op': 'pending', 'sudo_user': 'alice'}}, answer
    finally:
        await server.stop()
    assert not path.exists(), 'the socket is removed when the server stops'


async def test_another_user_is_refused_and_logged(tmp_path):
    """Verify that a process of any other user is refused by the server's own check, and logged."""
    path = tmp_path / 'control.sock'
    server = ControlServer(path, echo, audit=AuditLog(tmp_path / 'audit.log'), peer_uid=lambda conn: 12345)
    await server.start()
    try:
        answer = await call(path, {'op': 'approve', 'job': 'j-1'})
    finally:
        await server.stop()
    assert answer == {'error': "refused: only the server's own user may use control.sock"}, answer
    assert events(tmp_path, 'control_refused')[-1]['uid'] == 12345, 'the refusal is logged with the user id'


def test_a_server_that_is_not_running(tmp_path):
    """Verify that a command finds no server, whether the socket is missing or left over, and says so."""
    with pytest.raises(NotRunning) as caught:
        send(tmp_path / 'control.sock', {'op': 'pending'})
    assert str(caught.value) == 'the server is not running', str(caught.value)
    stale = tmp_path / 'stale.sock'
    with socket.socket(socket.AF_UNIX) as left:
        left.bind(str(stale))
    with pytest.raises(NotRunning):
        send(stale, {'op': 'pending'})


def test_the_peer_user_comes_from_the_operating_system():
    """Verify that the user of the connecting process is read from the socket itself."""
    first, second = socket.socketpair(socket.AF_UNIX)
    with first, second:
        assert peer_uid(first) == os.getuid(), 'the operating system reports the peer'


async def test_a_handler_error_is_answered_not_fatal(tmp_path):
    """Verify that a handler that raises answers with an error and the server carries on."""
    async def broken(request):
        raise ValueError(f'cannot do {request["op"]}')

    path = tmp_path / 'control.sock'
    server = ControlServer(path, broken, audit=AuditLog(tmp_path / 'audit.log'))
    await server.start()
    try:
        assert await call(path, {'op': 'x'}) == {'error': 'cannot do x'}, 'the error is answered'
        assert await call(path, {'op': 'y'}) == {'error': 'cannot do y'}, 'the server is still there'
    finally:
        await server.stop()


async def test_a_broken_request_is_refused(tmp_path):
    """Verify that a request that is not JSON is answered with an error."""
    path = tmp_path / 'control.sock'
    server = ControlServer(path, echo, audit=AuditLog(tmp_path / 'audit.log'))
    await server.start()
    try:
        def raw():
            with socket.socket(socket.AF_UNIX) as conn:
                conn.connect(str(path))
                conn.sendall(b'not json\n')
                return conn.makefile('rb').readline()

        assert b'error' in await asyncio.to_thread(raw), 'a broken request gets an error'
    finally:
        await server.stop()


async def test_a_request_that_is_not_an_object_is_refused(tmp_path):
    """Verify that JSON that is not an object is answered with an error, rather than reaching the handler."""
    path = tmp_path / 'control.sock'
    server = ControlServer(path, echo, audit=AuditLog(tmp_path / 'audit.log'))
    await server.start()
    try:
        def raw():
            with socket.socket(socket.AF_UNIX) as conn:
                conn.connect(str(path))
                conn.sendall(b'["pending"]\n')
                return conn.makefile('rb').readline()

        answer = await asyncio.to_thread(raw)
    finally:
        await server.stop()
    assert answer == b'{"error": "a broken request: a request is a JSON object"}\n', answer


async def test_a_connection_that_fails_is_dropped_and_the_server_carries_on(tmp_path):
    """Verify that a connection whose socket fails is closed quietly, and the next one is answered."""
    path = tmp_path / 'control.sock'
    failing = [True]

    def peer(_conn):
        if failing:
            failing.pop()
            raise OSError('the socket went away')
        return os.getuid()

    server = ControlServer(path, echo, audit=AuditLog(tmp_path / 'audit.log'), peer_uid=peer)
    await server.start()
    try:
        with pytest.raises((NotRunning, ConnectionResetError)):
            await call(path, {'op': 'pending'})
        assert await call(path, {'op': 'pending'}) == {'echo': {'op': 'pending'}}, 'the next connection is answered'
    finally:
        await server.stop()


async def test_stopping_a_server_that_never_started_removes_a_left_over_socket(tmp_path):
    """Verify that stopping a server that never listened still removes a socket left from an earlier run."""
    path = tmp_path / 'control.sock'
    path.write_text('')
    await ControlServer(path, echo, audit=AuditLog(tmp_path / 'audit.log')).stop()
    assert not path.exists(), 'the left-over socket is gone'


async def test_a_server_that_closes_without_answering_is_not_running(tmp_path):
    """Verify that a socket that takes the request and closes without an answer counts as no server."""
    path = tmp_path / 'control.sock'

    async def hang_up(reader, writer):
        await reader.readline()
        writer.close()

    server = await asyncio.start_unix_server(hang_up, path=str(path))
    try:
        with pytest.raises(NotRunning) as caught:
            await call(path, {'op': 'pending'})
    finally:
        server.close()
        await server.wait_closed()
    assert str(caught.value) == 'the server is not running', str(caught.value)
