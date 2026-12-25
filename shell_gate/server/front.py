"""What runs in front of the MCP SDK: `allow_from` at accept, the `Origin` check, the token, the size limit, TLS."""
import errno
import ipaddress
import json
import socket
import ssl
import time
from collections.abc import Awaitable, Callable, Iterable, MutableMapping, Sequence
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

from shell_gate.audit import AuditLog, RefusalCap
from shell_gate.gate import Gate
from shell_gate.server.tokens import TokenStore
from shell_gate.server.tools import INSTRUCTIONS, TOOLS, call_tool

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class ListenError(Exception):
    """The server cannot listen where its configuration says."""


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Return an address as one to compare, an IPv4-mapped IPv6 address as IPv4, or None.

    Args:
        text: The address, which may carry an IPv6 zone after `%`.

    Returns:
        The address, or None when the text is no address.
    """
    try:
        parsed = ipaddress.ip_address(text.split('%')[0])
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return parsed.ipv4_mapped
    return parsed


def allowed(peer: str, allow_from: Iterable[str]) -> bool:
    """Return whether a client's address is one of the exact addresses `allow_from` lists.

    Args:
        peer: The client's address, as the connection reports it.
        allow_from: The addresses `allow_from` lists.

    Returns:
        True when the address is listed.
    """
    address = _address(peer)
    return address is not None and any(address == _address(item) for item in allow_from)


class AllowFromSocket(socket.socket):
    """A listening socket whose accept closes any client outside `allow_from` before a byte is read."""

    allow_from: Callable[[], Sequence[str]]
    refused: RefusalCap

    def accept(self) -> tuple[socket.socket, Any]:
        """Accept one connection, closing it at once, and logging it, when its address is not allowed.

        Returns:
            The connection and its address.

        Raises:
            ConnectionAbortedError: When the address is not allowed, which the server takes as a dropped connection.
        """
        conn, address = super().accept()
        if allowed(address[0], self.allow_from()):
            return conn, address
        conn.close()
        self.refused.refuse(address[0], reason='not in allow_from')
        raise ConnectionAbortedError(errno.ECONNABORTED, f'{address[0]} is not in allow_from')


def listening_socket(address: str, port: int, *, allow_from: Callable[[], Sequence[str]],
                     refused: RefusalCap) -> AllowFromSocket:
    """Listen on one address and port, never another one; a port in use stops startup, naming it.

    Args:
        address: The address to listen on.
        port: The port to listen on.
        allow_from: Returns the addresses allowed now, so a reload applies to the next connection.
        refused: Counts and logs the connections refused.

    Returns:
        The listening socket.

    Raises:
        ListenError: When the port is in use or the address cannot be listened on.
    """
    family = socket.AF_INET6 if ':' in address else socket.AF_INET
    sock = AllowFromSocket(family, socket.SOCK_STREAM)
    sock.allow_from = allow_from
    sock.refused = refused
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((address, port))
        sock.listen(128)
    except OSError as error:
        sock.close()
        if error.errno == errno.EADDRINUSE:
            raise ListenError(f'port {port} on {address} is already in use') from error
        raise ListenError(f'cannot listen on {address} port {port}: {error.strerror}') from error
    return sock


def tls_context(cert: Path, key: Path) -> ssl.SSLContext:
    """Return the server's TLS context, which speaks TLS 1.3 only.

    Args:
        cert: The server's certificate.
        key: The certificate's private key.

    Returns:
        The context.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(str(cert), str(key))
    return context


async def _reply(send: Send, status: int, text: str) -> None:
    """Send an error answer, as JSON, and end the request.

    Args:
        send: The ASGI `send` of the request.
        status: The HTTP status.
        text: The error.
    """
    body = json.dumps({'error': text}).encode()
    await send({'type': 'http.response.start', 'status': status,
                'headers': [(b'content-type', b'application/json'), (b'content-length', str(len(body)).encode())]})
    await send({'type': 'http.response.body', 'body': body})


class Front:
    """The checks every request passes before the SDK sees it: `Origin`, the token, then the size."""

    def __init__(self, inner: ASGIApp, *, tokens: TokenStore, audit: AuditLog, max_request_kb: Callable[[], int],
                 clock: Callable[[], float] = time.time) -> None:
        """Wrap the transport in the checks.

        Args:
            inner: The transport a request goes to once it passed every check.
            tokens: The token store each bearer token is checked against.
            audit: The audit log refusals go to.
            max_request_kb: Returns the largest request allowed, in KB, so a reload applies to the next request.
            clock: Returns the time the refusal caps count by; tests replace it.
        """
        self.inner = inner
        self.tokens = tokens
        self.audit = audit
        self.max_request_kb = max_request_kb
        self.origin_cap = RefusalCap(audit, 'origin_refused', clock=clock)
        self.token_cap = RefusalCap(audit, 'token_refused', clock=clock)

    def flush(self) -> None:
        """Write the counts of refusals past their caps, once their minute is over."""
        self.origin_cap.flush()
        self.token_cap.flush()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check one request and pass it on, or answer it with an error.

        Args:
            scope: The ASGI scope of the request.
            receive: The ASGI `receive` of the request.
            send: The ASGI `send` of the request.
        """
        if scope['type'] != 'http':
            return
        if scope['path'].rstrip('/') != '/mcp':
            await _reply(send, 404, 'not found')
            return
        headers = {key.decode('latin-1').lower(): value.decode('latin-1') for key, value in scope['headers']}
        peer = (scope.get('client') or ('unknown', 0))[0]
        if 'origin' in headers:
            self.origin_cap.refuse(peer)
            await _reply(send, 403, 'a request with an Origin header is refused')
            return
        name = self._token(headers.get('authorization'), peer)
        if name is None:
            await _reply(send, 401, 'a valid bearer token is required')
            return
        if scope['method'] != 'POST':
            await _reply(send, 405, 'only POST is served')
            return
        body = await self._body(headers, receive, name, peer)
        if body is None:
            await _reply(send, 413, f'the request is larger than {self.max_request_kb()} KB')
            return
        sent = False

        async def replay() -> Message:
            """Hand the transport the body already read, then the messages that follow.

            Returns:
                The whole body as one message the first time, then the next message from the client.
            """
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()

        await self.inner({**scope, 'shell_gate.token': name}, replay, send)

    def _token(self, header: str | None, peer: str) -> str | None:
        """Return the name of a valid bearer token, or log the refusal and return None.

        Args:
            header: The `Authorization` header; None when there was none.
            peer: The client's address, for the audit log.

        Returns:
            The token name, or None when the request is refused.
        """
        if not header:
            self.token_cap.refuse(peer, reason='missing')
            return None
        scheme, _, value = header.partition(' ')
        kind, name = ('unknown', None)
        if scheme.lower() == 'bearer' and value.strip():
            kind, name = self.tokens.identify(value.strip())
        if kind == 'valid':
            return name
        if kind == 'revoked':
            self.token_cap.refuse(peer, reason='revoked', name=name)
        else:
            self.token_cap.refuse(peer, reason='unknown')
        return None

    async def _body(self, headers: dict[str, str], receive: Receive, name: str, peer: str) -> bytes | None:
        """Read the whole body, or log it and return None once it is larger than the limit.

        Args:
            headers: The request's headers, by lowercase name.
            receive: The ASGI `receive` of the request.
            name: The name of the token the request came with, for the audit log.
            peer: The client's address, for the audit log.

        Returns:
            The body, or None when it is larger than `limits.max_request_kb`.
        """
        limit = self.max_request_kb() * 1024
        declared = headers.get('content-length')
        if declared is not None and declared.isdigit() and int(declared) > limit:
            self.audit.try_write('oversized', token=name, size=int(declared), limit=limit, address=peer)
            return None
        chunks: list[bytes] = []
        count = 0
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                break
            chunk = message.get('body', b'')
            count += len(chunk)
            if count > limit:
                self.audit.try_write('oversized', token=name, size=count, limit=limit, address=peer)
                return None
            chunks.append(chunk)
            if not message.get('more_body'):
                break
        return b''.join(chunks)


def build_mcp(gate: Gate) -> Server[Any, Any]:
    """Return the MCP server: the layer's own tools and schemas, and its instructions.

    Args:
        gate: The gate that runs the calls.

    Returns:
        The server.
    """
    server: Server[Any, Any] = Server('shell-gate', instructions=INSTRUCTIONS)

    @server.list_tools()  # type: ignore[no-untyped-call,untyped-decorator]
    async def list_tools() -> list[types.Tool]:
        """List the layer's tools.

        Returns:
            The tools, with their schemas.
        """
        return TOOLS

    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def handle(name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
        """Run a tool call and return its answer as one text block.

        Args:
            name: The tool called.
            arguments: The arguments as the client sent them; None counts as no arguments.

        Returns:
            The answer, marked as an error when the call was refused.
        """
        request = server.request_context.request
        token = str(request.scope['shell_gate.token']) if request is not None else ''
        is_error, text = await call_tool(gate, token, name, arguments if arguments is not None else {})
        return types.CallToolResult(content=[types.TextContent(type='text', text=text)], isError=is_error)

    del list_tools, handle
    return server


def session_manager(server: Server[Any, Any]) -> StreamableHTTPSessionManager:
    """Return the Streamable HTTP transport, stateless: no session, no stream to resume, no GET stream.

    Args:
        server: The MCP server.

    Returns:
        The session manager.
    """
    return StreamableHTTPSessionManager(
        app=server, json_response=True, stateless=True,
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        max_request_body_size=1 << 40,
    )
