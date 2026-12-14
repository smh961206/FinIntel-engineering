from __future__ import annotations

import atexit
import http.client
import ipaddress
import select
import socket
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from urllib.parse import urlsplit

AddressResolver = Callable[[str, int], Sequence[str]]

_MAX_HTTP_BODY_BYTES = 16 * 1024 * 1024
_PINS_TTL_SECONDS = 30.0
_SOCKET_TIMEOUT_SECONDS = 30.0
_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def _is_public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return address.is_global and not address.is_multicast


def resolve_public_addresses(host: str, port: int) -> tuple[str, ...]:
    """Resolve all addresses and reject the target if any address is not public."""

    normalized_host = host.lower().rstrip(".")
    if not normalized_host:
        raise ValueError("target host is empty")
    try:
        literal = ipaddress.ip_address(normalized_host)
    except ValueError:
        try:
            records = socket.getaddrinfo(
                normalized_host,
                port,
                type=socket.SOCK_STREAM,
            )
        except OSError as exc:
            raise ValueError("target host could not be resolved") from exc
        addresses = {str(record[4][0]) for record in records}
    else:
        addresses = {str(literal)}
    if not addresses:
        raise ValueError("target host resolved to no addresses")
    if any(not _is_public_address(address) for address in addresses):
        raise ValueError("target host resolved to a non-public address")
    return tuple(sorted(addresses, key=lambda item: (ipaddress.ip_address(item).version, item)))


@dataclass(frozen=True)
class PinnedAddress:
    host: str
    port: int
    address: str


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, address: str, port: int, *, timeout: float) -> None:
        self.address = address
        super().__init__(host, port, timeout=timeout)

    def connect(self) -> None:
        self.sock = socket.create_connection((self.address, self.port), self.timeout)


class _ProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    egress_proxy: PinnedEgressProxy


class PinnedEgressProxy:
    """Loopback HTTP proxy that resolves once, validates, and pins every upstream."""

    def __init__(
        self,
        *,
        resolver: AddressResolver = resolve_public_addresses,
        allow_private_targets_for_test: bool = False,
        allow_nonstandard_https_ports_for_test: bool = False,
        pins_ttl_s: float = _PINS_TTL_SECONDS,
    ) -> None:
        self.resolver = resolver
        self.allow_private_targets_for_test = allow_private_targets_for_test
        self.allow_nonstandard_https_ports_for_test = allow_nonstandard_https_ports_for_test
        self.pins_ttl_s = pins_ttl_s
        self._server: _ProxyServer | None = None
        self._thread: threading.Thread | None = None
        self._pins: dict[tuple[str, int], tuple[str, float]] = {}
        self._lock = threading.Lock()
        self.resolver_calls = 0
        self.upstream_connections = 0
        self.rejected_connections = 0
        self.relay_errors = 0

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("egress proxy has not started")
        host, port = cast(tuple[str, int], self._server.server_address)
        return f"http://{host}:{port}"

    def start(self) -> None:
        if self._server is not None:
            return
        server = _ProxyServer(("127.0.0.1", 0), _EgressProxyHandler)
        server.egress_proxy = self
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="finintel-poc03-egress-proxy",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        server = self._server
        if server is None:
            return
        self._server = None
        server.shutdown()
        server.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=5)

    def __enter__(self) -> PinnedEgressProxy:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: Any,
    ) -> None:
        del exc_type, exc, traceback
        self.stop()

    def pinned_address(self, host: str, port: int) -> str:
        normalized_host = host.lower().rstrip(".")
        key = (normalized_host, port)
        now = time.monotonic()
        with self._lock:
            cached = self._pins.get(key)
            if cached is not None and cached[1] > now:
                return cached[0]
            self.resolver_calls += 1
            try:
                addresses = tuple(self.resolver(normalized_host, port))
            except (OSError, ValueError):
                self.rejected_connections += 1
                raise
            if not addresses:
                self.rejected_connections += 1
                raise ValueError("target host resolved to no addresses")
            if not self.allow_private_targets_for_test and any(
                not _is_public_address(address) for address in addresses
            ):
                self.rejected_connections += 1
                raise ValueError("target host resolved to a non-public address")
            address = min(
                addresses,
                key=lambda item: (ipaddress.ip_address(item).version, item),
            )
            self._pins[key] = (address, now + self.pins_ttl_s)
            self.upstream_connections += 1
            return address

    def record_relay_error(self) -> None:
        with self._lock:
            self.relay_errors += 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "resolver_calls": self.resolver_calls,
                "upstream_connections": self.upstream_connections,
                "rejected_connections": self.rejected_connections,
                "relay_errors": self.relay_errors,
                "active_pins": len(self._pins),
            }


class _EgressProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        del format, args

    @property
    def _proxy(self) -> PinnedEgressProxy:
        return cast(_ProxyServer, self.server).egress_proxy

    def do_CONNECT(self) -> None:
        try:
            host, port = self._authority(self.path)
            if port != 443 and not self._proxy.allow_nonstandard_https_ports_for_test:
                raise ValueError("CONNECT target must use port 443")
            address = self._proxy.pinned_address(host, port)
            upstream = socket.create_connection(
                (address, port),
                timeout=_SOCKET_TIMEOUT_SECONDS,
            )
        except (OSError, ValueError):
            self.send_error(403, "Blocked target")
            return
        try:
            self.send_response(200, "Connection Established")
            self.end_headers()
            self.connection.settimeout(_SOCKET_TIMEOUT_SECONDS)
            upstream.settimeout(_SOCKET_TIMEOUT_SECONDS)
            try:
                _relay_bidirectional(self.connection, upstream)
            except OSError:
                self._proxy.record_relay_error()
        finally:
            upstream.close()
            self.close_connection = True

    def do_GET(self) -> None:
        self._forward_http()

    def do_HEAD(self) -> None:
        self._forward_http()

    def do_POST(self) -> None:
        self._forward_http()

    def do_PUT(self) -> None:
        self._forward_http()

    def do_PATCH(self) -> None:
        self._forward_http()

    def do_DELETE(self) -> None:
        self._forward_http()

    def _forward_http(self) -> None:
        try:
            parsed = urlsplit(self.path)
            if parsed.scheme != "http" or parsed.username is not None:
                raise ValueError("proxy request must be an absolute HTTP URL")
            host = (parsed.hostname or "").lower().rstrip(".")
            if not host:
                raise ValueError("proxy request has no host")
            port = parsed.port or 80
            body = self._request_body()
            address = self._proxy.pinned_address(host, port)
        except (OSError, ValueError):
            self.send_error(403, "Blocked target")
            return
        request_target = parsed.path or "/"
        if parsed.query:
            request_target = f"{request_target}?{parsed.query}"
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in _HOP_BY_HOP_HEADERS
        }
        headers.setdefault("Host", self.headers.get("Host", host))
        connection = _PinnedHTTPConnection(
            host,
            address,
            port,
            timeout=_SOCKET_TIMEOUT_SECONDS,
        )
        try:
            connection.request(self.command, request_target, body=body, headers=headers)
            response = connection.getresponse()
            response_body = response.read(_MAX_HTTP_BODY_BYTES + 1)
            if len(response_body) > _MAX_HTTP_BODY_BYTES:
                raise ValueError("proxy response exceeded byte limit")
        except (OSError, ValueError, http.client.HTTPException):
            self.send_error(502, "Upstream request failed")
            return
        finally:
            connection.close()
        self.send_response_only(response.status, response.reason)
        for key, value in response.getheaders():
            if key.lower() not in _HOP_BY_HOP_HEADERS:
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(response_body)
        self.wfile.flush()

    def _request_body(self) -> bytes | None:
        if self.headers.get("Transfer-Encoding"):
            raise ValueError("chunked HTTP proxy bodies are not supported")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return None
        length = int(raw_length)
        if length < 0 or length > _MAX_HTTP_BODY_BYTES:
            raise ValueError("proxy request body exceeds configured limit")
        return self.rfile.read(length)

    @staticmethod
    def _authority(value: str) -> tuple[str, int]:
        parsed = urlsplit(f"//{value}")
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is None
        ):
            raise ValueError("CONNECT authority is invalid")
        return host, parsed.port


def _relay_bidirectional(left: socket.socket, right: socket.socket) -> None:
    peers = {left: right, right: left}
    while True:
        readable, _, _ = select.select([left, right], [], [], _SOCKET_TIMEOUT_SECONDS)
        if not readable:
            return
        for source in readable:
            chunk = source.recv(64 * 1024)
            if not chunk:
                return
            peers[source].sendall(chunk)


_browser_proxy_lock = threading.Lock()
_browser_proxy: PinnedEgressProxy | None = None


def browser_egress_proxy() -> PinnedEgressProxy:
    """Return the process-wide loopback proxy used by authorized Chromium sessions."""

    global _browser_proxy
    with _browser_proxy_lock:
        if _browser_proxy is None:
            proxy = PinnedEgressProxy()
            proxy.start()
            _browser_proxy = proxy
            atexit.register(proxy.stop)
        return _browser_proxy
