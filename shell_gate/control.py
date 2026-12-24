"""`control.sock`: how the commands on the gate machine reach the running server, for its own user only."""
import asyncio
import json
import os
import socket
import struct
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from shell_gate.audit import AuditLog

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
LOCAL_PEERCRED = 0x001


class NotRunning(Exception):
    """No server answers on the instance's socket."""


def peer_uid(sock: Any) -> int:
    """Return the user the connecting process runs as, as the operating system reports it.

    Args:
        sock: The connected Unix socket.

    Returns:
        The user ID of the process on the other end.
    """
    if sys.platform.startswith('linux'):
        data = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
        return int(struct.unpack('3i', data)[1])
    data = sock.getsockopt(0, LOCAL_PEERCRED, struct.calcsize('IIh16I'))  # pragma: no cover - macOS only
    return int(struct.unpack_from('II', data)[1])  # pragma: no cover - macOS only


class ControlServer:
    """Answers the commands on the gate machine, one JSON line each way, from processes of the server's user."""

    def __init__(self, path: Path, handler: Handler, *, audit: AuditLog,
                 peer_uid: Callable[[Any], int] = peer_uid) -> None:  # pylint: disable=redefined-outer-name
        """Set up the server; nothing listens until `start`.

        Args:
            path: Where the socket is made, `control.sock` in the instance folder.
            handler: Answers one request, a JSON object, with one JSON object.
            audit: The audit log, which records refused connections.
            peer_uid: Returns the user a connected socket belongs to; tests replace it.
        """
        self.path = path
        self.handler = handler
        self.audit = audit
        self.peer_uid = peer_uid
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        """Listen on the socket, which only its owner can open."""
        self.path.unlink(missing_ok=True)
        old = os.umask(0o177)
        try:
            self.server = await asyncio.start_unix_server(self._serve, path=str(self.path), limit=1 << 20)
        finally:
            os.umask(old)
        self.path.chmod(0o600)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Answer one connection: one request line in, one answer line out.

        Args:
            reader: Reads the request from the connection.
            writer: Writes the answer to the connection, and closes it.
        """
        try:
            uid = self.peer_uid(writer.get_extra_info('socket'))
            if uid != os.getuid():
                self.audit.try_write('control_refused', uid=uid)
                answer: dict[str, Any] = {'error': "refused: only the server's own user may use control.sock"}
            else:
                line = await reader.readline()
                try:
                    request = json.loads(line)
                    if not isinstance(request, dict):
                        raise ValueError('a request is a JSON object')
                except ValueError as error:
                    answer = {'error': f'a broken request: {error}'}
                else:
                    try:
                        answer = await self.handler(request)
                    except Exception as error:  # pylint: disable=broad-exception-caught
                        answer = {'error': str(error)}
            writer.write((json.dumps(answer, ensure_ascii=False) + '\n').encode())
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def stop(self) -> None:
        """Stop listening and remove the socket."""
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
        self.path.unlink(missing_ok=True)


def send(path: Path, request: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """Send one request to the running server and return its answer.

    Args:
        path: The running server's socket.
        request: The request to send.
        timeout: Seconds to wait for the answer; None waits as long as it takes.

    Returns:
        The server's answer.

    Raises:
        NotRunning: When no server listens on the socket, or it closed the connection without answering.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        try:
            conn.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError) as error:
            raise NotRunning('the server is not running') from error
        conn.sendall((json.dumps(request, ensure_ascii=False) + '\n').encode())
        with conn.makefile('rb') as answers:
            line = answers.readline()
    if not line:
        raise NotRunning('the server is not running')
    answer: dict[str, Any] = json.loads(line)
    return answer
