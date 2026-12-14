from __future__ import annotations

import http.client
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from finintel_poc03.egress_security import PinnedEgressProxy
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright


class _OriginHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits: ClassVar[list[str]] = []

    def log_message(self, format: str, *args: Any) -> None:
        del format, args

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path or self.path
        self.hits.append(path)
        if path != "/page":
            self.send_error(404)
            return
        body = b"<html><head><title>pinned-ok</title></head><body>ok</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def _origin_server() -> Iterator[tuple[ThreadingHTTPServer, int]]:
    _OriginHandler.hits = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OriginHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _tls_server_context(tmp_path: Path) -> ssl.SSLContext:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "rebind.invalid")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("rebind.invalid")]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_path = tmp_path / "origin.key"
    certificate_path = tmp_path / "origin.crt"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_path, key_path)
    return context


@contextmanager
def _tls_origin_server(tmp_path: Path) -> Iterator[tuple[ThreadingHTTPServer, int]]:
    _OriginHandler.hits = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OriginHandler)
    server.socket = _tls_server_context(tmp_path).wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_proxy_pins_first_resolution_and_reuses_it_for_later_requests() -> None:
    calls: list[tuple[str, int]] = []

    def resolver(host: str, port: int) -> tuple[str, ...]:
        calls.append((host, port))
        if len(calls) > 1:
            raise AssertionError("DNS must not be resolved again while the pin is valid")
        return ("127.0.0.1",)

    with (
        _origin_server() as (server, port),
        PinnedEgressProxy(
            resolver=resolver,
            allow_private_targets_for_test=True,
        ) as proxy,
    ):
        proxy_host, proxy_port = proxy.url.removeprefix("http://").rsplit(":", 1)
        for _ in range(2):
            connection = http.client.HTTPConnection(proxy_host, int(proxy_port), timeout=5)
            connection.request(
                "GET",
                f"http://rebind.invalid:{port}/page",
                headers={"Host": f"rebind.invalid:{port}"},
            )
            response = connection.getresponse()
            assert response.status == 200
            assert b"pinned-ok" in response.read()
            connection.close()

    assert calls == [("rebind.invalid", port)]
    assert _OriginHandler.hits == ["/page", "/page"]
    assert server.server_address[1] == port
    assert proxy.snapshot() == {
        "resolver_calls": 1,
        "upstream_connections": 1,
        "rejected_connections": 0,
        "relay_errors": 0,
        "active_pins": 1,
    }


def test_proxy_rejects_a_target_if_any_resolved_address_is_private() -> None:
    calls: list[tuple[str, int]] = []

    def resolver(host: str, port: int) -> tuple[str, ...]:
        calls.append((host, port))
        return ("93.184.216.34", "127.0.0.1")

    with (
        PinnedEgressProxy(resolver=resolver) as proxy,
        pytest.raises(ValueError, match="non-public"),
    ):
        proxy.pinned_address("mixed.invalid", 443)

    assert calls == [("mixed.invalid", 443)]
    assert proxy.rejected_connections == 1


def test_chromium_uses_pinned_proxy_without_second_dns_resolution() -> None:
    calls: list[tuple[str, int]] = []

    def resolver(host: str, port: int) -> tuple[str, ...]:
        calls.append((host, port))
        if len(calls) > 1:
            raise AssertionError("Chromium bypassed the pinned address")
        return ("127.0.0.1",)

    with (
        _origin_server() as (_server, port),
        PinnedEgressProxy(
            resolver=resolver,
            allow_private_targets_for_test=True,
        ) as proxy,
    ):
        playwright = sync_playwright().start()
        try:
            browser = playwright.chromium.launch(
                headless=True,
                proxy={
                    "server": proxy.url,
                    "bypass": "<-loopback>",
                },
                args=[
                    "--disable-quic",
                    "--proxy-bypass-list=<-loopback>",
                ],
            )
        except PlaywrightError as exc:
            playwright.stop()
            pytest.skip(f"Playwright Chromium unavailable: {type(exc).__name__}")
        try:
            page = browser.new_page()
            page.goto(f"http://rebind.invalid:{port}/page", wait_until="load")
            assert page.title() == "pinned-ok"
        finally:
            browser.close()
            playwright.stop()

    assert calls == [("rebind.invalid", port)]
    assert _OriginHandler.hits
    assert set(_OriginHandler.hits) == {"/page"}


def test_chromium_https_connect_uses_pinned_proxy_without_second_resolution(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, int]] = []

    def resolver(host: str, port: int) -> tuple[str, ...]:
        calls.append((host, port))
        if len(calls) > 1:
            raise AssertionError("Chromium HTTPS CONNECT bypassed the pinned address")
        return ("127.0.0.1",)

    with (
        _tls_origin_server(tmp_path) as (_server, port),
        PinnedEgressProxy(
            resolver=resolver,
            allow_private_targets_for_test=True,
            allow_nonstandard_https_ports_for_test=True,
        ) as proxy,
    ):
        playwright = sync_playwright().start()
        try:
            browser = playwright.chromium.launch(
                headless=True,
                proxy={
                    "server": proxy.url,
                    "bypass": "<-loopback>",
                },
                args=[
                    "--disable-quic",
                    "--proxy-bypass-list=<-loopback>",
                ],
            )
        except PlaywrightError as exc:
            playwright.stop()
            pytest.skip(f"Playwright Chromium unavailable: {type(exc).__name__}")
        try:
            context = browser.new_context(ignore_https_errors=True)
            page = context.new_page()
            page.goto(f"https://rebind.invalid:{port}/page", wait_until="load")
            assert page.title() == "pinned-ok"
        finally:
            browser.close()
            playwright.stop()

    assert calls == [("rebind.invalid", port)]
    assert "/page" in _OriginHandler.hits
