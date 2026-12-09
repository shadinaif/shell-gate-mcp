"""`control.sock`: the socket the commands on the gate machine use to reach the running server, its own user only."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import struct
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def peer_uid(sock: socket.socket) -> int | None:
    """The user the connecting process runs as, as the operating system reports it."""
    if sys.platform.startswith('linux'):
        data = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
        return int(struct.unpack('3i', data)[1])
    if sys.platform == 'darwin':  # pragma: no cover - the tests run this path on the macOS runner only
        data = sock.getsockopt(0, 1, 256)
        return int(struct.unpack_from('Ii', data)[1])
    return None  # pragma: no cover


class ControlServer:
    """Serves one JSON request per connection and answers with one JSON line."""

    def __init__(self, path: Path, handler: Handler, refuse: Callable[[int | None], None]) -> None:
        self.path = path
        self.handler = handler
        self.refuse = refuse
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        """Listen on the socket, which only its owner can open."""
        if self.path.exists() or self.path.is_symlink():
            self.path.unlink()
        old = os.umask(0o177)
        try:
            self.server = await asyncio.start_unix_server(self._serve, path=str(self.path))
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)

    async def stop(self) -> None:
        """Stop listening and remove the socket."""
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
        self.path.unlink(missing_ok=True)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            sock = writer.get_extra_info('socket')
            uid = peer_uid(sock) if sock is not None else None
            if uid != os.getuid():
                self.refuse(uid)
                writer.write(json.dumps({'error': 'only the server\'s own user may use this socket'}).encode() + b'\n')
                return
            line = await reader.readline()
            try:
                request = json.loads(line)
            except ValueError:
                request = None
            if not isinstance(request, dict):
                answer: dict[str, Any] = {'error': 'not a request'}
            else:
                answer = await self.handler(request)
            writer.write(json.dumps(answer, ensure_ascii=False).encode() + b'\n')
            await writer.drain()
        finally:
            writer.close()


def send(path: Path, request: dict[str, Any], timeout_s: float = 60.0) -> dict[str, Any] | None:
    """Send one request to the running server; None when no server is running there."""
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout_s)
    try:
        client.connect(str(path))
    except (FileNotFoundError, ConnectionRefusedError):
        client.close()
        return None
    with client:
        client.sendall(json.dumps(request, ensure_ascii=False).encode() + b'\n')
        data = b''
        while not data.endswith(b'\n'):
            chunk = client.recv(65536)
            if not chunk:
                break
            data += chunk
    answer = json.loads(data) if data else {'error': 'no answer from the server'}
    return answer if isinstance(answer, dict) else {'error': 'not an answer'}
