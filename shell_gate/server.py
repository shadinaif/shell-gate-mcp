"""The MCP endpoint: who may connect, checked before any request reaches the SDK, and the tools behind it."""
from __future__ import annotations

import ipaddress
import socket
import ssl
from collections.abc import Callable
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

from shell_gate.audit import AuditLog, RefusalCap
from shell_gate.config import Config
from shell_gate.gate import Gate, json_answer
from shell_gate.tokens import TokenError, identify
from shell_gate.tools import INSTRUCTIONS, TOOLS, call_tool

Scope = dict[str, Any]
TOKEN_KEY = 'shell_gate.token'


def allowed(config: Callable[[], Config], address: str) -> bool:
    """Whether an address is listed in `allow_from`, compared as addresses, never as text."""
    try:
        host = ipaddress.ip_address(address.split('%', 1)[0])
    except ValueError:
        return False
    if isinstance(host, ipaddress.IPv6Address) and host.ipv4_mapped is not None:
        host = host.ipv4_mapped
    return any(host == ipaddress.ip_address(item) for item in config().listen.allow_from)


class AllowFromSocket(socket.socket):
    """A listening socket whose accept closes every connection from outside `allow_from` before any byte is read."""

    check: Callable[[str], bool] = staticmethod(lambda address: False)
    refuse: Callable[[str], object] = staticmethod(lambda address: None)

    def accept(self) -> tuple[socket.socket, Any]:
        while True:
            conn, address = super().accept()
            if self.check(address[0]):
                return conn, address
            conn.close()
            self.refuse(address[0])


def listening_socket(address: str, port: int, check: Callable[[str], bool],
                     refuse: Callable[[str], object]) -> AllowFromSocket:
    """Bind the one listen address; a port in use stops startup, naming it."""
    family = socket.AF_INET6 if ':' in address else socket.AF_INET
    plain = socket.socket(family, socket.SOCK_STREAM)
    plain.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        plain.bind((address, port))
    except OSError as error:
        plain.close()
        raise OSError(error.errno, f'cannot listen on {address} port {port}: {error.strerror}') from error
    plain.listen(128)
    plain.setblocking(False)
    sock = AllowFromSocket(plain.family, plain.type, plain.proto, fileno=plain.detach())
    sock.check = check
    sock.refuse = refuse
    return sock


def tls_context(cert: str, key: str) -> ssl.SSLContext:
    """TLS 1.3 only: no cipher suite to choose or weaken, and forward secrecy on every connection."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(cert, key)
    return context


def build_mcp(gate_ref: Callable[[], Gate]) -> Server[Any, Any]:
    """The MCP server: its instructions, its tools, and one text block of compact JSON per answer."""
    server: Server[Any, Any] = Server('shell-gate-mcp', instructions=INSTRUCTIONS)

    @server.list_tools()  # type: ignore[no-untyped-call, untyped-decorator]
    async def list_tools() -> list[types.Tool]:
        return [types.Tool(name=tool.name, description=tool.description, inputSchema=tool.input_schema())
                for tool in TOOLS]

    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def handle(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        request = server.request_context.request
        token = str(request.scope[TOKEN_KEY]) if request is not None else ''
        answer, is_error = await call_tool(gate_ref(), token, name, arguments)
        return types.CallToolResult(content=[types.TextContent(type='text', text=json_answer(answer))],
                                    isError=is_error)

    del list_tools, handle
    return server


async def _respond(send: Callable[..., Any], status: int, text: str) -> None:
    await send({'type': 'http.response.start', 'status': status,
                'headers': [(b'content-type', b'text/plain; charset=utf-8'), (b'connection', b'close')]})
    await send({'type': 'http.response.body', 'body': text.encode()})


class Front:
    """Checks every request before the SDK sees it: `allow_from`, no `Origin`, a valid token, then the size."""

    def __init__(self, config: Callable[[], Config], audit: AuditLog, caps: RefusalCap,
                 manager: StreamableHTTPSessionManager) -> None:
        self.config = config
        self.audit = audit
        self.caps = caps
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Callable[..., Any], send: Callable[..., Any]) -> None:
        if scope['type'] != 'http':
            return
        address = (scope.get('client') or ('', 0))[0]
        if not allowed(self.config, address):
            self.caps.refuse('not_in_allow_from', address)
            await _respond(send, 403, 'forbidden')
            return
        headers = {key.lower(): value for key, value in scope.get('headers', [])}
        if b'origin' in headers:
            self.caps.refuse('origin', address)
            await _respond(send, 403, 'requests with an Origin header are refused')
            return
        name = self._token(headers.get(b'authorization', b''), address)
        if name is None:
            await _respond(send, 401, 'a valid bearer token is required')
            return
        if scope.get('path') != '/mcp':
            await _respond(send, 404, 'not found')
            return
        if scope.get('method') != 'POST':
            await _respond(send, 405, 'only POST is served; there is no GET stream and no session')
            return
        body = await self._body(scope, receive, name)
        if body is None:
            await _respond(send, 413, 'request too large')
            return
        scope = dict(scope)
        scope[TOKEN_KEY] = name
        scope['headers'] = [(k, v) for k, v in scope['headers'] if k.lower() != b'mcp-session-id']
        sent = False

        async def replay() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            message: dict[str, Any] = await receive()
            return message

        await self.manager.handle_request(scope, replay, send)

    def _token(self, header: bytes, address: str) -> str | None:
        value = header.decode('latin-1')
        if not value.startswith('Bearer ') or not value[7:].strip():
            self.caps.refuse('missing_token', address)
            return None
        try:
            entry = identify(self.config().paths.tokens, value[7:].strip())
        except TokenError as error:
            self.audit.try_write('token_file_error', error=str(error))
            return None
        if entry is None:
            self.caps.refuse('unknown_token', address)
            return None
        if entry.revoked is not None:
            self.caps.refuse('revoked_token', address, token=entry.name)
            return None
        return entry.name

    async def _body(self, scope: Scope, receive: Callable[..., Any], name: str) -> bytes | None:
        limit = self.config().max_request_kb * 1024
        headers = {key.lower(): value for key, value in scope.get('headers', [])}
        declared = headers.get(b'content-length')
        if declared is not None and declared.isdigit() and int(declared) > limit:
            self.audit.try_write('oversized', token=name, size=int(declared), limit=limit)
            return None
        chunks = []
        size = 0
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return b''
            chunk = message.get('body', b'')
            size += len(chunk)
            if size > limit:
                self.audit.try_write('oversized', token=name, size=size, limit=limit, note='at least')
                return None
            chunks.append(chunk)
            if not message.get('more_body'):
                return b''.join(chunks)


def session_manager(gate_ref: Callable[[], Gate]) -> StreamableHTTPSessionManager:
    """A stateless manager: no `Mcp-Session-Id`, no stream to resume, each request checked by its own token."""
    return StreamableHTTPSessionManager(
        app=build_mcp(gate_ref), json_response=True, stateless=True,
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        max_request_body_size=1 << 30,
    )
