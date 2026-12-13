from __future__ import annotations

import json
import threading
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import pytest
from finintel_poc03.budget_guard import (
    CHROMIUM_NETWORK_SAFETY_ARGS,
    AllowedOrigin,
    BudgetDenied,
    BudgetedHttpClient,
    BudgetedMediaDownloader,
    BudgetedPlaywrightApiClient,
    BudgetedTransportError,
    BudgetPolicy,
    DenialReason,
    RequestBudgetGuard,
    RequestCategory,
    RequestIntent,
    SQLiteBudgetLedger,
    guarded_browser_context,
    guarded_browser_launch,
)
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Request, sync_playwright


class _ServerState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.hits: Counter[str] = Counter()
        self.headers: dict[str, list[dict[str, str]]] = {}

    def record(self, path: str, headers: dict[str, str]) -> None:
        with self.lock:
            self.hits[path] += 1
            self.headers.setdefault(path, []).append(headers)


class _TestServer(ThreadingHTTPServer):
    state: _ServerState


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        server = cast(_TestServer, self.server)
        server.state.record(path, {key.lower(): value for key, value in self.headers.items()})
        if path == "/ok":
            self._send(HTTPStatus.OK, b"ok", content_type="text/html")
        elif path == "/fail":
            self._send(HTTPStatus.INTERNAL_SERVER_ERROR, b"failed")
        elif path == "/redirect":
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", "/redirect-target")
            self.end_headers()
        elif path == "/redirect-target":
            self._send(HTTPStatus.OK, b"target", content_type="text/html")
        elif path == "/blocked-redirect":
            port = server.server_address[1]
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", f"http://localhost:{port}/ok")
            self.end_headers()
        elif path == "/cross-redirect":
            port = server.server_address[1]
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", f"http://localhost:{port}/credential-target")
            self.end_headers()
        elif path == "/credential-target":
            self._send(HTTPStatus.OK, b"credential target")
        elif path == "/range":
            payload = b"0123456789abcdef"
            range_header = self.headers.get("Range", "")
            start_text, end_text = range_header.removeprefix("bytes=").split("-", 1)
            start = int(start_text)
            end = min(int(end_text), len(payload) - 1)
            body = payload[start : end + 1]
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/media":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            for _ in range(8):
                self.wfile.write(b"x" * 8)
        elif path == "/media-slow":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b"y" * 8)
                    self.wfile.flush()
                    time.sleep(0.03)
            except BrokenPipeError:
                return
        elif path == "/media-large":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"x" * 100)
        elif path == "/page":
            body = b"""
                <!doctype html>
                <html><body>
                  <img src="/asset.svg">
                  <script>fetch('/api').catch(() => null);</script>
                </body></html>
            """
            self._send(HTTPStatus.OK, body, content_type="text/html")
        elif path == "/asset.svg":
            self._send(
                HTTPStatus.OK,
                b'<svg xmlns="http://www.w3.org/2000/svg"></svg>',
                content_type="image/svg+xml",
            )
        elif path == "/api":
            self._send(HTTPStatus.OK, b"{}", content_type="application/json")
        elif path == "/popup":
            self._send(HTTPStatus.OK, b"<html><body>popup</body></html>", content_type="text/html")
        elif path == "/sw.js":
            self._send(
                HTTPStatus.OK,
                b"self.addEventListener('fetch', () => {});",
                content_type="application/javascript",
            )
        elif path == "/socket":
            self._send(HTTPStatus.BAD_REQUEST, b"websocket should be blocked")
        else:
            self._send(HTTPStatus.NOT_FOUND, b"not found")

    def _send(
        self,
        status: HTTPStatus,
        body: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@pytest.fixture
def local_server() -> Iterator[tuple[_TestServer, str]]:
    server = _TestServer(("127.0.0.1", 0), _Handler)
    server.state = _ServerState()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield server, f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _policy(
    origin: str,
    *,
    total: int = 300,
    navigation: int = 300,
    business: int = 300,
    login: int = 300,
    static: int = 300,
    media_requests: int = 10,
    media_bytes: int = 1024,
    valid_from: float = 0,
    valid_until: float = 1_000,
) -> BudgetPolicy:
    parsed_origin = AllowedOrigin.parse(origin, allow_insecure_http_for_test=True)
    return BudgetPolicy(
        authorization_id="fixture-auth",
        approval_reference="tests/test_budget_guard.py:offline-fixture",
        allowed_origins=(parsed_origin,),
        login_origins=(),
        business_origins=(parsed_origin,),
        valid_from=valid_from,
        valid_until=valid_until,
        total_request_limit=total,
        business_request_limit=business,
        login_request_limit=login,
        navigation_request_limit=navigation,
        static_request_limit=static,
        media_request_limit=media_requests,
        media_byte_limit=media_bytes,
        allowed_methods=("GET", "HEAD"),
    )


def _guard(
    tmp_path: Path,
    policy: BudgetPolicy,
    *,
    now: float = 100,
) -> RequestBudgetGuard:
    ledger = SQLiteBudgetLedger(tmp_path / "budget.sqlite3")
    ledger.create_authorization(policy, now=now)
    return RequestBudgetGuard(ledger, policy.authorization_id, clock=lambda: now)


def test_301st_request_never_reaches_local_server(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=300, navigation=300))
    client = BudgetedHttpClient(guard)

    for _ in range(300):
        response = client.get(f"{origin}/ok?token=fixture", category=RequestCategory.NAVIGATION)
        assert response.status == 200

    with pytest.raises(BudgetDenied) as denied:
        client.get(f"{origin}/ok?token=fixture", category=RequestCategory.NAVIGATION)

    assert denied.value.reason == DenialReason.TOTAL_QUOTA_EXHAUSTED
    assert server.state.hits["/ok"] == 300
    assert guard.evidence()["usage"]["total_requests"] == 300


def test_concurrent_requests_cannot_consume_last_slot_twice(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=300, navigation=300))
    client = BudgetedHttpClient(guard)
    for _ in range(299):
        client.get(f"{origin}/ok", category=RequestCategory.NAVIGATION)

    def request() -> bool:
        try:
            BudgetedHttpClient(guard).get(
                f"{origin}/ok",
                category=RequestCategory.NAVIGATION,
            )
            return True
        except BudgetDenied:
            return False

    with ThreadPoolExecutor(max_workers=16) as executor:
        outcomes = list(executor.map(lambda _: request(), range(16)))

    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 15
    assert server.state.hits["/ok"] == 300


def test_failed_requests_and_retries_are_counted(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=10, business=10))

    response = BudgetedHttpClient(guard).get(
        f"{origin}/fail",
        category=RequestCategory.BUSINESS_API,
        attempts=3,
    )

    assert response.status == 500
    assert server.state.hits["/fail"] == 3
    assert guard.evidence()["usage"]["total_requests"] == 3


def test_redirect_rechecks_target_and_quota(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=10, navigation=10))

    response = BudgetedHttpClient(guard).get(
        f"{origin}/redirect",
        category=RequestCategory.NAVIGATION,
    )

    assert response.status == 200
    assert response.redirect_count == 1
    assert server.state.hits["/redirect"] == 1
    assert server.state.hits["/redirect-target"] == 1
    assert guard.evidence()["usage"]["total_requests"] == 2


def test_redirect_outside_scope_is_blocked_before_target(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=10, navigation=10))

    with pytest.raises(BudgetDenied) as denied:
        BudgetedHttpClient(guard).get(
            f"{origin}/blocked-redirect",
            category=RequestCategory.NAVIGATION,
        )

    assert denied.value.reason == DenialReason.TARGET_NOT_ALLOWED
    assert server.state.hits["/blocked-redirect"] == 1
    assert server.state.hits["/ok"] == 0


def test_cross_origin_redirect_does_not_forward_credentials(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    port = server.server_address[1]
    first = AllowedOrigin.parse(origin, allow_insecure_http_for_test=True)
    second = AllowedOrigin.parse(
        f"http://localhost:{port}",
        allow_insecure_http_for_test=True,
    )
    policy = BudgetPolicy(
        authorization_id="cross-origin-fixture",
        approval_reference="tests:cross-origin",
        allowed_origins=(first, second),
        login_origins=(),
        business_origins=(first, second),
        valid_from=0,
        valid_until=1_000,
        total_request_limit=10,
        business_request_limit=10,
        login_request_limit=10,
        navigation_request_limit=10,
        static_request_limit=10,
        media_request_limit=10,
        media_byte_limit=100,
    )
    guard = _guard(tmp_path, policy)

    with pytest.raises(BudgetDenied) as denied:
        BudgetedHttpClient(guard).get(
            f"{origin}/cross-redirect",
            category=RequestCategory.BUSINESS_API,
            headers={"Authorization": "Bearer MUST_NOT_FORWARD"},
        )

    assert denied.value.reason == DenialReason.TARGET_NOT_ALLOWED
    assert server.state.hits["/cross-redirect"] == 1
    assert server.state.hits["/credential-target"] == 0


def test_new_context_and_process_instance_share_persistent_budget(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    policy = _policy(origin, total=2, navigation=2)
    guard = _guard(tmp_path, policy)
    BudgetedHttpClient(guard).get(f"{origin}/ok", category=RequestCategory.NAVIGATION)

    restarted = RequestBudgetGuard(guard.ledger, policy.authorization_id, clock=lambda: 100)
    BudgetedHttpClient(restarted).get(f"{origin}/ok", category=RequestCategory.NAVIGATION)
    with pytest.raises(BudgetDenied):
        BudgetedHttpClient(restarted).get(
            f"{origin}/ok",
            category=RequestCategory.NAVIGATION,
        )

    assert server.state.hits["/ok"] == 2


def test_unknown_category_is_denied_before_network(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=10))

    with pytest.raises(BudgetDenied) as denied:
        BudgetedHttpClient(guard).get(
            f"{origin}/ok",
            category=RequestCategory.UNKNOWN,
        )

    assert denied.value.reason == DenialReason.CATEGORY_NOT_ALLOWED
    assert server.state.hits["/ok"] == 0


def test_other_resource_with_static_suffix_is_not_unknown(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _server, origin = local_server
    guard = _guard(tmp_path, _policy(origin))
    request = cast(
        Request,
        type(
            "FakeRequest",
            (),
            {"url": f"{origin}/opaque-resource", "resource_type": "other"},
        )(),
    )

    assert guard._classify_playwright_request(request) == RequestCategory.STATIC_RESOURCE


def test_disallowed_auxiliary_method_does_not_close_guard(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    guard = _guard(tmp_path, _policy(origin))

    with pytest.raises(BudgetDenied) as denied:
        guard.reserve(
            RequestIntent(
                method="POST",
                url=f"{origin}/telemetry",
                category=RequestCategory.BUSINESS_API,
            )
        )

    assert denied.value.reason == DenialReason.METHOD_NOT_ALLOWED
    assert guard.closed_reason is None
    BudgetedHttpClient(guard).get(f"{origin}/ok", category=RequestCategory.NAVIGATION)


def test_only_explicit_login_paths_may_use_post(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    parsed_origin = AllowedOrigin.parse(origin, allow_insecure_http_for_test=True)
    policy = BudgetPolicy(
        authorization_id="post-fixture",
        approval_reference="tests:login-post",
        allowed_origins=(parsed_origin,),
        login_origins=(parsed_origin,),
        business_origins=(parsed_origin,),
        valid_from=0,
        valid_until=1_000,
        total_request_limit=10,
        business_request_limit=10,
        login_request_limit=10,
        navigation_request_limit=10,
        static_request_limit=10,
        media_request_limit=10,
        media_byte_limit=100,
        allowed_methods=("GET", "HEAD", "POST"),
    )
    guard = _guard(tmp_path, policy)

    with pytest.raises(BudgetDenied) as denied:
        guard.reserve(
            RequestIntent(
                method="POST",
                url=f"{origin}/aweme/v1/web/comment/publish",
                category=RequestCategory.BUSINESS_API,
            )
        )

    assert denied.value.reason == DenialReason.METHOD_NOT_ALLOWED


def test_readonly_webcast_post_is_allowed(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    parsed_origin = AllowedOrigin.parse(origin, allow_insecure_http_for_test=True)
    policy = BudgetPolicy(
        authorization_id="webcast-post-fixture",
        approval_reference="tests:webcast-post",
        allowed_origins=(parsed_origin,),
        login_origins=(),
        business_origins=(parsed_origin,),
        valid_from=0,
        valid_until=1_000,
        total_request_limit=10,
        business_request_limit=10,
        login_request_limit=10,
        navigation_request_limit=10,
        static_request_limit=10,
        media_request_limit=10,
        media_byte_limit=100,
        allowed_methods=("GET", "HEAD", "POST"),
    )
    guard = _guard(tmp_path, policy)

    reservation = guard.reserve(
        RequestIntent(
            method="POST",
            url=f"{origin}/webcast/room/web/enter/",
            category=RequestCategory.BUSINESS_API,
        )
    )

    assert reservation.category == RequestCategory.BUSINESS_API


def test_expiry_and_revocation_block_future_requests(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    now = [100.0]
    policy = _policy(origin, total=10, navigation=10, valid_until=200)
    ledger = SQLiteBudgetLedger(tmp_path / "budget.sqlite3")
    ledger.create_authorization(policy, now=now[0])
    guard = RequestBudgetGuard(ledger, policy.authorization_id, clock=lambda: now[0])
    client = BudgetedHttpClient(guard)
    client.get(f"{origin}/ok", category=RequestCategory.NAVIGATION)

    now[0] = 201.0
    with pytest.raises(BudgetDenied) as expired:
        client.get(f"{origin}/ok", category=RequestCategory.NAVIGATION)
    assert expired.value.reason == DenialReason.AUTHORIZATION_EXPIRED

    revoked_policy = BudgetPolicy(
        authorization_id="revoked-auth",
        approval_reference="tests/test_budget_guard.py:revoked-fixture",
        allowed_origins=policy.allowed_origins,
        login_origins=(),
        business_origins=policy.business_origins,
        valid_from=0,
        valid_until=1_000,
        total_request_limit=10,
        business_request_limit=10,
        login_request_limit=10,
        navigation_request_limit=10,
        static_request_limit=10,
        media_request_limit=10,
        media_byte_limit=100,
    )
    ledger.create_authorization(revoked_policy, now=100)
    revoked_guard = RequestBudgetGuard(ledger, revoked_policy.authorization_id, clock=lambda: 100)
    BudgetedHttpClient(revoked_guard).get(
        f"{origin}/ok",
        category=RequestCategory.NAVIGATION,
    )
    revoked_guard.revoke()
    with pytest.raises(BudgetDenied) as revoked:
        BudgetedHttpClient(revoked_guard).get(
            f"{origin}/ok",
            category=RequestCategory.NAVIGATION,
        )
    assert revoked.value.reason == DenialReason.GUARD_CLOSED
    assert server.state.hits["/ok"] == 2


def test_media_download_stops_at_byte_limit(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    guard = _guard(
        tmp_path,
        _policy(origin, total=10, media_requests=4, media_bytes=25),
    )
    destination = tmp_path / "media.bin"

    result = BudgetedMediaDownloader(guard, chunk_bytes=8).download(
        f"{origin}/media",
        destination,
    )

    assert result.bytes_written == 25
    assert result.limit_reached is True
    assert destination.stat().st_size == 25
    assert guard.evidence()["usage"]["media_bytes"] == 25


def test_range_media_download_counts_requested_bytes(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(
        tmp_path,
        _policy(origin, total=10, media_requests=4, media_bytes=100),
    )
    destination = tmp_path / "range.bin"

    result = BudgetedMediaDownloader(guard).download(
        f"{origin}/range",
        destination,
        byte_range=(2, 5),
    )

    assert result.bytes_written == 4
    assert destination.read_bytes() == b"2345"
    assert server.state.headers["/range"][0]["range"] == "bytes=2-5"
    assert guard.evidence()["usage"]["media_bytes"] == 4


def test_concurrent_media_streams_share_one_byte_budget(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(
        tmp_path,
        _policy(origin, total=10, media_requests=10, media_bytes=40),
    )

    def download(index: int) -> tuple[int, str | None]:
        try:
            result = BudgetedMediaDownloader(guard, chunk_bytes=8).download(
                f"{origin}/media",
                tmp_path / f"concurrent-{index}.bin",
            )
            return result.bytes_written, None
        except BudgetDenied as exc:
            return 0, exc.reason.value

    with ThreadPoolExecutor(max_workers=4) as executor:
        outcomes = list(executor.map(download, range(4)))
    written = [item[0] for item in outcomes]

    sizes = {path.name: path.stat().st_size for path in tmp_path.glob("concurrent-*.bin")}
    assert sum(written) <= 40
    assert sum(sizes.values()) == 40
    assert server.state.hits["/media"] == 4
    assert guard.evidence()["usage"]["media_bytes"] == 40


def test_revocation_interrupts_inflight_media_download(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    guard = _guard(
        tmp_path,
        _policy(origin, total=10, media_requests=4, media_bytes=1_000),
    )
    destination = tmp_path / "interrupted.bin"
    errors: list[DenialReason] = []

    def download() -> None:
        try:
            BudgetedMediaDownloader(guard, chunk_bytes=8).download(
                f"{origin}/media-slow",
                destination,
            )
        except BudgetDenied as exc:
            errors.append(exc.reason)

    thread = threading.Thread(target=download)
    thread.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if destination.exists() and destination.stat().st_size >= 16:
            break
        time.sleep(0.02)
    guard.revoke()
    thread.join(timeout=5)

    assert thread.is_alive() is False
    assert len(errors) == 1
    assert errors[0] in {
        DenialReason.AUTHORIZATION_REVOKED,
        DenialReason.GUARD_CLOSED,
    }
    assert 0 < destination.stat().st_size < 320


def test_expiry_interrupts_inflight_media_download(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    now = [100.0]
    policy = _policy(
        origin,
        total=10,
        media_requests=4,
        media_bytes=1_000,
        valid_until=120,
    )
    ledger = SQLiteBudgetLedger(tmp_path / "budget.sqlite3")
    ledger.create_authorization(policy, now=now[0])
    guard = RequestBudgetGuard(ledger, policy.authorization_id, clock=lambda: now[0])
    destination = tmp_path / "expired.bin"
    errors: list[DenialReason] = []

    def download() -> None:
        try:
            BudgetedMediaDownloader(guard, chunk_bytes=8).download(
                f"{origin}/media-slow",
                destination,
            )
        except BudgetDenied as exc:
            errors.append(exc.reason)

    thread = threading.Thread(target=download)
    thread.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if destination.exists() and destination.stat().st_size >= 16:
            break
        time.sleep(0.02)
    now[0] = 121.0
    thread.join(timeout=5)

    assert thread.is_alive() is False
    assert errors == [DenialReason.AUTHORIZATION_EXPIRED]
    assert 0 < destination.stat().st_size < 320


def test_known_media_length_over_limit_is_not_read_or_written(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    guard = _guard(
        tmp_path,
        _policy(origin, total=10, media_requests=4, media_bytes=50),
    )
    destination = tmp_path / "large.bin"

    with pytest.raises(BudgetDenied) as denied:
        BudgetedMediaDownloader(guard).download(f"{origin}/media-large", destination)

    assert denied.value.reason == DenialReason.MEDIA_BYTES_EXHAUSTED
    assert not destination.exists()


def test_storage_failure_fails_closed_before_network(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    policy = _policy(origin, total=10, navigation=10)
    ledger = SQLiteBudgetLedger(tmp_path / "budget.sqlite3")
    ledger.create_authorization(policy, now=100)
    guard = RequestBudgetGuard(ledger, policy.authorization_id, clock=lambda: 100)
    for path in tmp_path.glob("budget.sqlite3*"):
        path.unlink()

    with pytest.raises(BudgetDenied) as denied:
        BudgetedHttpClient(guard).get(
            f"{origin}/ok",
            category=RequestCategory.NAVIGATION,
        )

    assert denied.value.reason == DenialReason.STORAGE_FAILURE
    assert server.state.hits["/ok"] == 0


def test_evidence_omits_query_fragments_and_secrets(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=10, business=10))
    BudgetedHttpClient(guard).get(
        f"{origin}/ok?token=QUERY_SECRET&auth=COOKIE_LIKE_VALUE",
        category=RequestCategory.BUSINESS_API,
    )

    evidence = json.dumps(guard.evidence(), ensure_ascii=False)

    assert "QUERY_SECRET" not in evidence
    assert "COOKIE_LIKE_VALUE" not in evidence
    assert "http://127.0.0.1" not in evidence
    assert "request_fingerprint" in evidence


def test_transport_exception_omits_target_and_query(tmp_path: Path) -> None:
    origin = "http://127.0.0.1:1"
    guard = _guard(tmp_path, _policy(origin, total=1, navigation=1))

    with pytest.raises(BudgetedTransportError) as error:
        BudgetedHttpClient(guard, timeout_s=0.5).get(
            f"{origin}/unreachable?token=TRANSPORT_SECRET",
            category=RequestCategory.NAVIGATION,
        )

    assert str(error.value) == "network request failed"
    assert "TRANSPORT_SECRET" not in str(error.value)
    assert origin not in str(error.value)


def test_playwright_context_blocks_service_worker_websocket_and_counts_popups(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(
        tmp_path,
        _policy(
            origin,
            total=20,
            navigation=10,
            business=5,
            static=5,
        ),
    )
    playwright = sync_playwright().start()
    try:
        browser = guarded_browser_launch(playwright)
    except PlaywrightError as exc:
        playwright.stop()
        pytest.skip(f"Playwright Chromium unavailable: {type(exc).__name__}")
    try:
        context = guarded_browser_context(
            browser,
            guard,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        page = context.new_page()
        page.goto(f"{origin}/page", wait_until="load")
        page.wait_for_timeout(500)

        service_worker_usable = page.evaluate(
            """
            async () => {
              if (!('serviceWorker' in navigator)) return false;
              try {
                await navigator.serviceWorker.register('/sw.js');
                return true;
              } catch {
                return false;
              }
            }
            """
        )
        assert service_worker_usable is False
        assert server.state.hits["/sw.js"] == 0
        channel_state = page.evaluate(
            """
            () => ({
              worker: typeof Worker === 'undefined',
              sharedWorker: typeof SharedWorker === 'undefined',
              webTransport: typeof WebTransport === 'undefined',
              rtc: typeof RTCPeerConnection === 'undefined',
              beacon: navigator.sendBeacon('/beacon', 'payload'),
            })
            """
        )
        assert channel_state == {
            "worker": True,
            "sharedWorker": True,
            "webTransport": True,
            "rtc": True,
            "beacon": False,
        }
        assert server.state.hits["/beacon"] == 0

        with context.expect_page() as popup_info:
            page.evaluate("window.open('/popup', '_blank')")
        popup = popup_info.value
        popup.wait_for_load_state("load")
        popup.close()

        page.goto(f"{origin}/redirect", wait_until="load")
        assert server.state.hits["/redirect"] == 1
        assert server.state.hits["/redirect-target"] == 1
        assert guard.evidence()["usage"]["navigation_requests"] == 4

        page.evaluate(
            f"window.__guardWs = new WebSocket('ws://127.0.0.1:{server.server_address[1]}/socket')"
        )
        page.wait_for_timeout(500)
        assert guard.closed_reason is None
        assert server.state.hits["/socket"] == 0
        assert server.state.hits["/api"] == 1
        assert server.state.hits["/popup"] == 1
    finally:
        browser.close()
        playwright.stop()


def test_playwright_api_context_redirect_is_preflighted(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=3, navigation=3))
    playwright = sync_playwright().start()
    try:
        browser = guarded_browser_launch(playwright)
    except PlaywrightError as exc:
        playwright.stop()
        pytest.skip(f"Playwright Chromium unavailable: {type(exc).__name__}")
    try:
        context = guarded_browser_context(browser, guard)
        body, redirects = BudgetedPlaywrightApiClient(context.request, guard).get_bytes(
            f"{origin}/redirect",
            category=RequestCategory.NAVIGATION,
        )
        assert body == b"target"
        assert redirects == 1
        assert server.state.hits["/redirect"] == 1
        assert server.state.hits["/redirect-target"] == 1
        assert guard.evidence()["usage"]["navigation_requests"] == 2
        context.close()
    finally:
        browser.close()
        playwright.stop()


def test_playwright_api_context_has_no_hidden_retry(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=3, business=3))
    playwright = sync_playwright().start()
    try:
        browser = guarded_browser_launch(playwright)
    except PlaywrightError as exc:
        playwright.stop()
        pytest.skip(f"Playwright Chromium unavailable: {type(exc).__name__}")
    try:
        context = guarded_browser_context(browser, guard)
        response = BudgetedPlaywrightApiClient(context.request, guard).get(
            f"{origin}/fail",
            category=RequestCategory.BUSINESS_API,
        )
        assert response.status == 500
        assert server.state.hits["/fail"] == 1
        assert guard.evidence()["usage"]["business_requests"] == 1
        context.close()
    finally:
        browser.close()
        playwright.stop()


def test_playwright_cross_origin_redirect_fails_closed(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    port = server.server_address[1]
    first = AllowedOrigin.parse(origin, allow_insecure_http_for_test=True)
    second = AllowedOrigin.parse(
        f"http://localhost:{port}",
        allow_insecure_http_for_test=True,
    )
    policy = BudgetPolicy(
        authorization_id="browser-cross-origin",
        approval_reference="tests:browser-cross-origin",
        allowed_origins=(first, second),
        login_origins=(),
        business_origins=(first, second),
        valid_from=0,
        valid_until=1_000,
        total_request_limit=10,
        business_request_limit=10,
        login_request_limit=10,
        navigation_request_limit=10,
        static_request_limit=10,
        media_request_limit=10,
        media_byte_limit=100,
    )
    guard = _guard(tmp_path, policy)
    playwright = sync_playwright().start()
    try:
        browser = guarded_browser_launch(playwright)
    except PlaywrightError as exc:
        playwright.stop()
        pytest.skip(f"Playwright Chromium unavailable: {type(exc).__name__}")
    try:
        context = guarded_browser_context(browser, guard)
        page = context.new_page()
        with pytest.raises(PlaywrightError):
            page.goto(f"{origin}/cross-redirect", wait_until="load")
        assert guard.closed_reason == DenialReason.TARGET_NOT_ALLOWED
        assert server.state.hits["/cross-redirect"] == 1
        assert server.state.hits["/credential-target"] == 0
    finally:
        browser.close()
        playwright.stop()


def test_new_playwright_context_does_not_reset_persistent_budget(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    server, origin = local_server
    guard = _guard(tmp_path, _policy(origin, total=3, navigation=2, business=1))
    playwright = sync_playwright().start()
    try:
        browser = guarded_browser_launch(playwright)
    except PlaywrightError as exc:
        playwright.stop()
        pytest.skip(f"Playwright Chromium unavailable: {type(exc).__name__}")
    try:
        for _ in range(2):
            context = guarded_browser_context(browser, guard)
            page = context.new_page()
            page.goto(f"{origin}/ok", wait_until="load")
            context.close()
        BudgetedHttpClient(guard).get(
            f"{origin}/ok",
            category=RequestCategory.BUSINESS_API,
        )
        with pytest.raises(BudgetDenied):
            BudgetedHttpClient(guard).get(
                f"{origin}/ok",
                category=RequestCategory.BUSINESS_API,
            )
        assert server.state.hits["/ok"] == 3
    finally:
        browser.close()
        playwright.stop()


def test_chromium_network_background_channels_are_disabled() -> None:
    args = " ".join(CHROMIUM_NETWORK_SAFETY_ARGS)
    assert "--disable-background-networking" in args
    assert "--disable-features=NetworkPrediction,Prerender2,SpeculationRulesPrefetch" in args
    assert "--disable-preconnect" in args
    assert "--disable-sync" in args


def test_media_scope_extension_requires_approval_and_stops_after_bytes(
    tmp_path: Path,
    local_server: tuple[_TestServer, str],
) -> None:
    _server, origin = local_server
    ledger = SQLiteBudgetLedger(tmp_path / "budget.sqlite3")
    policy = _policy(origin)
    ledger.create_authorization(policy, now=100)
    media_origin = AllowedOrigin(scheme="https", host="media.example.invalid", port=443)
    result = ledger.extend_media_scope(
        policy.authorization_id,
        (media_origin,),
        approval_reference="explicit-local-domain-review",
        now=100,
    )
    assert result["status"] == "MEDIA_SCOPE_EXTENDED"
    origins = ledger.policy_origins(policy.authorization_id)["allowed_origins"]
    assert media_origin in origins
    ledger.reserve_media_bytes(policy.authorization_id, 1, now=100)
    with pytest.raises(ValueError, match="after media bytes"):
        ledger.extend_media_scope(
            policy.authorization_id,
            (AllowedOrigin(scheme="https", host="later.example.invalid", port=443),),
            approval_reference="late-second-review",
            now=100,
        )
