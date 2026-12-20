"""公共媒体出口首包前串行换址、错误分类和兼容性。"""

import asyncio
import socket
import ssl
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.bili_media import connect_media_tls, read_failure_detail, relay, serve_media
from finintel.auth.platform_credentials import Platform

URL = "https://edge.example/live/main.flv?sign=private_fixture"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\n"


def upstream(ip: str, response: bytes, *, close: bool = True) -> tuple[asyncio.StreamReader, Mock]:
    reader = asyncio.StreamReader()
    reader.feed_data(response)
    if close:
        reader.feed_eof()
    writer = Mock(spec=asyncio.StreamWriter)
    writer.get_extra_info.return_value = (ip, 443)
    return reader, writer


def written(client: Mock) -> bytes:
    return b"".join(call.args[0] for call in client.write.call_args_list)


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("fault", ["reset", "eof", "timeout", "empty_200", "stuck_200"])
def test_failed_first_response_rotates_before_committing_any_media(
    platform: Platform, fault: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def check() -> None:
        initial = OK if fault in ("empty_200", "stuck_200") else b""
        first = upstream("8.8.8.8", initial, close=fault not in ("timeout", "stuck_200"))
        if fault == "reset":
            first[0].set_exception(ConnectionResetError("private_fixture"))
        second = upstream("1.1.1.1", OK + b"FLV")
        resolver = AsyncMock(return_value=("8.8.8.8", "1.1.1.1"))
        client = Mock(spec=asyncio.StreamWriter)

        sockets = [Mock(), Mock()]

        async def connect(**kwargs: object) -> tuple[asyncio.StreamReader, Mock]:
            assert kwargs["server_hostname"] == "edge.example"
            if kwargs["sock"] is sockets[0]:
                return first
            first[1].close.assert_called_once()
            client.write.assert_not_called()
            assert kwargs["sock"] is sockets[1]
            return second

        with (
            patch("finintel.auth.bili_media._tcp_connection", side_effect=sockets) as tcp,
            patch("asyncio.open_connection", side_effect=connect) as opener,
            patch("finintel.auth.bili_media.FIRST_ADDRESS_SECONDS", 0.03),
        ):
            async with asyncio.timeout(1):
                await relay(
                    URL,
                    resolver,
                    client,
                    room="123",
                    platform=platform,
                    continuous=True,
                    trusted_cdn=True,
                    diagnostics=True,
                )
        assert opener.await_count == 2
        assert [call.args[0] for call in tcp.await_args_list] == ["8.8.8.8", "1.1.1.1"]
        resolver.assert_awaited_once_with("edge.example")
        assert written(client) == b"200\nFLV"
        second[1].close.assert_called_once()
        assert "private_fixture" not in caplog.text

    asyncio.run(check())


@pytest.mark.parametrize(
    ("status", "expected"),
    [(403, b"403\n"), (429, b"429\n"), (404, b"404\n"), (502, b"503\nHTTP_502\n")],
)
def test_explicit_http_result_never_triggers_ip_rotation(status: int, expected: bytes) -> None:
    async def check() -> None:
        first = upstream(
            "8.8.8.8", f"HTTP/1.1 {status} Reply\r\nContent-Length: 0\r\n\r\n".encode()
        )
        client = Mock(spec=asyncio.StreamWriter)
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", return_value=first) as connect,
        ):
            await relay(
                URL,
                AsyncMock(return_value=("8.8.8.8", "1.1.1.1")),
                client,
                room="123",
                platform="douyin",
                continuous=True,
                trusted_cdn=True,
                diagnostics=True,
            )
        assert written(client) == expected
        connect.assert_awaited_once()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("fault", "detail"),
    [
        (ConnectionRefusedError(), "TCP_REFUSED"),
        (ConnectionResetError(), "TCP_RESET"),
        (TimeoutError(), "TCP_TIMEOUT"),
        (OSError(), "TCP_FAILED"),
        (ssl.SSLCertVerificationError(), "TLS_CERTIFICATE"),
        (ssl.SSLError(), "TLS_FAILED"),
        (ConnectionResetError(), "TLS_RESET"),
        (TimeoutError(), "TLS_TIMEOUT"),
        (OSError(), "TLS_FAILED"),
        (b"", "HTTP_EOF"),
        (OK, "FIRST_BYTE_EOF"),
    ],
)
def test_startup_failure_is_classified_without_leaking_upstream_details(
    fault: OSError | bytes, detail: str
) -> None:
    async def check() -> None:
        client = Mock(spec=asyncio.StreamWriter)
        attempt = upstream("8.8.8.8", fault) if isinstance(fault, bytes) else fault
        with (
            patch("socket.socket") as factory,
            patch.object(asyncio.get_running_loop(), "sock_connect") as dial,
            patch("asyncio.open_connection", side_effect=[attempt]) as tls,
        ):
            factory.return_value.getpeername.return_value = ("8.8.8.8", 443)
            if detail.startswith("TCP_"):
                dial.side_effect = fault
            await relay(
                URL,
                AsyncMock(return_value=("8.8.8.8",)),
                client,
                room="123",
                platform="douyin",
                continuous=True,
                trusted_cdn=True,
                diagnostics=True,
            )
            if detail.startswith("TCP_"):
                tls.assert_not_called()
            if isinstance(fault, OSError):
                factory.return_value.close.assert_called_once()
        assert written(client) == b"503\n" + detail.encode() + b"\n"
        reader = asyncio.StreamReader()
        reader.feed_data(written(client)[4:])
        assert await read_failure_detail(reader) == detail

    asyncio.run(check())


def test_dns_failure_and_legacy_diagnostic_fallback() -> None:
    async def check() -> None:
        client = Mock(spec=asyncio.StreamWriter)
        with patch("finintel.auth.bili_media._tcp_connection") as connect:
            await relay(
                URL,
                AsyncMock(side_effect=TimeoutError()),
                client,
                room="123",
                continuous=True,
                trusted_cdn=True,
                diagnostics=True,
            )
        assert written(client) == b"503\nDNS_TIMEOUT\n"
        connect.assert_not_called()
        reader = asyncio.StreamReader()
        async with asyncio.timeout(1):
            assert await read_failure_detail(reader) == "NETWORK"
        reader.feed_data(b"private_fixture\nHTTP_500")
        reader.feed_eof()
        assert await read_failure_detail(reader) == "NETWORK"
        assert await read_failure_detail(reader) == "NETWORK"
        assert await read_failure_detail(reader) == "NETWORK"

    asyncio.run(check())


def test_no_new_connection_after_first_media_byte() -> None:
    async def check() -> None:
        client = Mock(spec=asyncio.StreamWriter)
        first = upstream("8.8.8.8", OK + b"F")
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", return_value=first) as connect,
        ):
            await relay(
                URL,
                AsyncMock(return_value=("8.8.8.8", "1.1.1.1")),
                client,
                room="123",
                continuous=True,
                trusted_cdn=True,
                diagnostics=True,
            )
        connect.assert_awaited_once()
        assert written(client) == b"200\nF"

    asyncio.run(check())


def test_complete_hls_body_does_not_wait_for_tls_shutdown() -> None:
    from finintel.auth.hls_media import fetch_hls

    async def check() -> None:
        address = "https://edge.example/live/playlist.m3u8?sign=private_fixture"
        reader, writer = upstream("8.8.8.8", OK + b"TS!")
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", return_value=(reader, writer)) as connect,
        ):
            status, final, body = await fetch_hls(
                address, AsyncMock(return_value=("8.8.8.8",)), "123", "douyin"
            )
        assert (status, final, body) == (200, address, b"TS!")
        assert connect.await_args is not None
        assert connect.await_args.kwargs["ssl_shutdown_timeout"] == 2
        writer.close.assert_called_once()
        writer.wait_closed.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("ip", "family"), [("8.8.8.8", socket.AF_INET), ("2606:4700:4700::1111", socket.AF_INET6)]
)
def test_tls_uses_connected_numeric_socket_and_verified_sni(ip: str, family: int) -> None:
    async def check() -> None:
        peer = upstream(ip, OK + b"FLV")
        loop = asyncio.get_running_loop()
        with (
            patch("socket.socket") as factory,
            patch.object(loop, "sock_connect") as dial,
            patch("asyncio.open_connection", return_value=peer) as tls,
        ):
            sock = factory.return_value
            sock.getpeername.return_value = (ip, 443)
            assert await connect_media_tls("edge.example", AsyncMock(return_value=(ip,))) == peer
        factory.assert_called_once_with(family, socket.SOCK_STREAM)
        sock.setblocking.assert_called_once_with(False)
        dial.assert_awaited_once_with(sock, (ip, 443))
        assert tls.await_args is not None
        assert not tls.await_args.args
        assert tls.await_args.kwargs["sock"] is sock
        assert tls.await_args.kwargs["server_hostname"] == "edge.example"
        context = tls.await_args.kwargs["ssl"]
        assert context.check_hostname
        assert context.verify_mode == ssl.CERT_REQUIRED
        sock.close.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize("before_handshake", [True, False])
def test_peer_change_closes_socket_or_tls_stream(before_handshake: bool) -> None:
    async def check() -> None:
        peer = upstream("1.1.1.1", b"")
        with (
            patch("socket.socket") as factory,
            patch.object(asyncio.get_running_loop(), "sock_connect"),
            patch("asyncio.open_connection", return_value=peer) as tls,
        ):
            sock = factory.return_value
            sock.getpeername.return_value = ("1.1.1.1" if before_handshake else "8.8.8.8", 443)
            with pytest.raises(ValueError, match="地址变化"):
                await connect_media_tls("edge.example", AsyncMock(return_value=("8.8.8.8",)))
        if before_handshake:
            sock.close.assert_called_once()
            tls.assert_not_called()
        else:
            peer[1].close.assert_called_once()

    asyncio.run(check())


@pytest.mark.parametrize("stage", ["TCP", "TLS"])
def test_stalled_address_releases_socket_before_retry(
    stage: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def check() -> None:
        first, second = Mock(), Mock()
        first.getpeername.return_value = ("8.8.8.8", 443)
        second.getpeername.return_value = ("1.1.1.1", 443)
        client = Mock(spec=asyncio.StreamWriter)

        async def dial(sock: Mock, address: tuple[str, int]) -> None:
            if sock is first and stage == "TCP":
                await asyncio.Event().wait()
            if sock is second:
                first.close.assert_called_once()
                assert address == ("1.1.1.1", 443)

        async def handshake(*, sock: Mock, **kwargs: object) -> tuple[asyncio.StreamReader, Mock]:
            if sock is first:
                assert stage == "TLS"
                await asyncio.Event().wait()
            return upstream("1.1.1.1", OK + b"FLV")

        with (
            patch("socket.socket", side_effect=[first, second]),
            patch.object(asyncio.get_running_loop(), "sock_connect", side_effect=dial),
            patch("asyncio.open_connection", side_effect=handshake),
            patch("finintel.auth.bili_media.FIRST_ADDRESS_SECONDS", 0.03),
        ):
            async with asyncio.timeout(1):
                await relay(
                    URL,
                    AsyncMock(return_value=("8.8.8.8", "1.1.1.1")),
                    client,
                    room="123",
                    trusted_cdn=True,
                    continuous=True,
                )
        assert written(client) == b"200\nFLV"
        assert f"reason={stage}_TIMEOUT" in caplog.text
        assert "媒体首连取消" not in caplog.text

    asyncio.run(check())


@pytest.mark.parametrize("stage", ["DNS", "TCP", "TLS", "HTTP_HEADERS", "FIRST_BYTE"])
def test_collector_cancellation_logs_only_the_pending_stage(
    stage: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def check() -> None:
        ready = asyncio.Event()

        async def stall(*args: object, **kwargs: object) -> None:
            ready.set()
            await asyncio.Event().wait()

        resolver = AsyncMock(return_value=("8.8.8.8",))
        client = Mock(spec=asyncio.StreamWriter)
        reader, writer = upstream("8.8.8.8", b"")
        with (
            patch("socket.socket") as factory,
            patch.object(asyncio.get_running_loop(), "sock_connect") as dial,
            patch("asyncio.open_connection", return_value=(reader, writer)) as tls,
            patch.object(reader, "read") as read,
        ):
            sock = factory.return_value
            sock.getpeername.return_value = ("8.8.8.8", 443)
            if stage == "FIRST_BYTE":

                async def wait_for_body(size: int) -> bytes:
                    read.side_effect = stall
                    return OK

                read.side_effect = wait_for_body
            else:
                {"DNS": resolver, "TCP": dial, "TLS": tls, "HTTP_HEADERS": read}[
                    stage
                ].side_effect = stall
            task = asyncio.create_task(
                relay(URL, resolver, client, room="123", continuous=True, trusted_cdn=True)
            )
            await asyncio.wait_for(ready.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            if stage == "DNS":
                factory.assert_not_called()
            elif stage in ("TCP", "TLS"):
                sock.close.assert_called_once()
            else:
                writer.close.assert_called_once()
        client.write.assert_not_called()
        assert f"stage={stage}" in caplog.text
        assert not any(
            value in caplog.text for value in ("edge.example", "8.8.8.8", "private_fixture")
        )

    asyncio.run(check())


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize(
    ("code", "reason"),
    [(socket.EAI_AGAIN, "DNS_TEMPORARY_FAILURE"), (socket.EAI_NONAME, "DNS_NAME_NOT_FOUND")],
)
def test_quick_dns_retries_before_flv_fallback(
    platform: Platform, code: int, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        error = socket.gaierror(code, "private_fixture")
        resolver = AsyncMock(side_effect=[error, ("8.8.8.8",)])
        client = Mock(spec=asyncio.StreamWriter)
        with (
            patch("asyncio.sleep", new_callable=AsyncMock) as wait,
            patch(
                "finintel.auth.bili_media._connect_address",
                return_value=upstream("8.8.8.8", OK + b"FLV"),
            ) as dial,
        ):
            await relay(
                URL,
                resolver,
                client,
                room="123",
                platform=platform,
                continuous=True,
                trusted_cdn=True,
                diagnostics=True,
            )
        assert resolver.await_count == 2
        wait.assert_awaited_once()
        assert wait.await_args is not None
        assert 0.2 <= wait.await_args.args[0] <= 0.5
        dial.assert_awaited_once()
        assert written(client).endswith(b"FLV")
        assert reason in caplog.text
        assert "retry=True protocol=FLV hop=0" in caplog.text
        assert "private_fixture" not in caplog.text
        assert "edge.example" not in caplog.text

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("answer", "expected", "calls"),
    [
        (socket.gaierror(socket.EAI_NONAME, "private_fixture"), "DNS_NAME_NOT_FOUND", 2),
        (socket.gaierror(socket.EAI_AGAIN, "private_fixture"), "DNS_TEMPORARY_FAILURE", 2),
        (OSError(5, "private_fixture"), "DNS_SYSTEM_ERROR", 1),
        ((), "DNS_EMPTY_RESULT", 1),
    ],
)
def test_dns_failure_categories(
    answer: OSError | tuple[()], expected: str, calls: int, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        resolver = AsyncMock(side_effect=[answer, answer])
        client = Mock(spec=asyncio.StreamWriter)
        with (
            patch("asyncio.sleep", new_callable=AsyncMock),
            patch("finintel.auth.bili_media._tcp_connection") as tcp,
        ):
            await relay(
                URL,
                resolver,
                client,
                room="123",
                continuous=True,
                trusted_cdn=True,
                diagnostics=True,
            )
        assert resolver.await_count == calls
        assert written(client) == f"503\n{expected}\n".encode()
        assert "private_fixture" not in caplog.text
        tcp.assert_not_called()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("code", "reason"),
    [(socket.EAI_AGAIN, "DNS_TEMPORARY_FAILURE"), (socket.EAI_NONAME, "DNS_NAME_NOT_FOUND")],
)
def test_dns_retry_respects_remaining_budget_and_public_address_check(
    code: int, reason: str
) -> None:
    from finintel.auth.bili_media import _FlvDnsRetry, _media_addresses

    async def exercise() -> None:
        clock = asyncio.get_running_loop().time
        failure = socket.gaierror(code, "temporary")
        resolve = AsyncMock(side_effect=[failure, failure, ("127.0.0.1",)])
        retry = _FlvDnsRetry(automatic=True)
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
            with pytest.raises(ConnectionError, match=reason):
                await _media_addresses(
                    "edge.example", resolve, flv_deadline=clock() + 1, dns_retry=retry
                )
            sleep.assert_not_awaited()
            with pytest.raises(ValueError, match="非公网"):
                await _media_addresses(
                    "edge.example", resolve, flv_deadline=clock() + 6, dns_retry=retry
                )
            sleep.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize("first_used_retry", [True, False])
def test_redirects_share_one_flv_dns_retry(platform: Platform, first_used_retry: bool) -> None:
    async def exercise() -> None:
        transient = socket.gaierror(socket.EAI_AGAIN, "private_fixture")
        good = ("8.8.8.8",)
        missing = socket.gaierror(socket.EAI_NONAME, "private_fixture")
        lookup = AsyncMock(
            side_effect=[*([missing] if first_used_retry else []), good, transient, good]
        )
        redirect = upstream(
            good[0],
            b"HTTP/1.1 302 Found\r\nLocation: https://next.example/main.flv?fixture=1\r\n\r\n",
        )
        client = Mock(spec=asyncio.StreamWriter)
        with (
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
            patch(
                "finintel.auth.bili_media._connect_address",
                side_effect=[redirect, upstream(good[0], OK + b"FLV")],
            ) as dial,
        ):
            await relay(
                URL,
                lookup,
                client,
                room="123",
                platform=platform,
                continuous=True,
                trusted_cdn=True,
                diagnostics=True,
            )
        sleep.assert_awaited_once()
        assert lookup.await_count == 3
        assert lookup.await_args_list[-1].args == ("next.example",)
        if first_used_retry:
            dial.assert_awaited_once()
            assert written(client) == b"503\nDNS_TEMPORARY_FAILURE\n"
        else:
            assert dial.await_count == 2
            assert written(client) == b"200\nFLV"

    asyncio.run(exercise())


@pytest.mark.parametrize("stage", ["backoff", "second_lookup"])
@pytest.mark.parametrize("code", [socket.EAI_AGAIN, socket.EAI_NONAME])
def test_flv_dns_retry_time_includes_backoff_and_lookup(stage: str, code: int) -> None:
    from finintel.auth.bili_media import _FlvDnsRetry, _media_addresses

    async def exercise() -> None:
        seen: list[str] = []
        blocked = asyncio.Event()

        async def lookup(host: str) -> tuple[str, ...]:
            seen.append(host)
            if len(seen) == 1:
                raise socket.gaierror(code, "private_fixture")
            await blocked.wait()
            return ("8.8.8.8",)

        async def backoff(_delay: float) -> None:
            if stage == "backoff":
                await blocked.wait()

        with (
            patch("finintel.auth.bili_media.DNS_RETRY_SECONDS", 0.03),
            patch("asyncio.sleep", side_effect=backoff),
        ):
            async with asyncio.timeout(1):
                with pytest.raises(ConnectionError, match="DNS_TIMEOUT"):
                    await _media_addresses(
                        "edge.example",
                        lookup,
                        flv_deadline=asyncio.get_running_loop().time() + 6,
                        dns_retry=_FlvDnsRetry(automatic=True),
                    )
        assert len(seen) == (1 if stage == "backoff" else 2)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("code", "reason"),
    [(socket.EAI_AGAIN, "DNS_TEMPORARY_FAILURE"), (socket.EAI_NONAME, "DNS_NAME_NOT_FOUND")],
)
def test_hls_dns_does_not_spend_flv_retry_budget(code: int, reason: str) -> None:
    async def exercise() -> None:
        lookup = AsyncMock(side_effect=socket.gaierror(code, "private_fixture"))
        with (
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
            pytest.raises(ConnectionError, match=reason),
        ):
            await connect_media_tls("edge.example", lookup)
        sleep.assert_not_awaited()
        lookup.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("automatic", [False, True])
def test_no_negative_confirmation_for_manual_or_slow_dns(automatic: bool) -> None:
    async def exercise() -> None:
        lookup = AsyncMock(side_effect=socket.gaierror(socket.EAI_NONAME, "fixture"))
        with (
            patch("finintel.auth.bili_media.DNS_FAST_NEGATIVE_SECONDS", -1 if automatic else 1),
            patch("asyncio.sleep", new_callable=AsyncMock) as wait,
        ):
            await relay(
                URL, lookup, Mock(spec=asyncio.StreamWriter), room="123", trusted_cdn=automatic
            )
        wait.assert_not_awaited()
        lookup.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
def test_noname_confirmation_is_shared_across_signatures_per_scope(platform: Platform) -> None:
    async def exercise() -> None:
        lookup = AsyncMock(side_effect=socket.gaierror(socket.EAI_NONAME, "fixture"))
        with (
            patch("asyncio.start_unix_server", return_value=AsyncMock()) as start,
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            await serve_media(Mock(spec=Path), lookup, None, continuous=True, platform=platform)
            assert start.await_args
            handle = start.await_args.args[0]
            scope = uuid4()
            for i, current in enumerate((scope, scope, uuid4())):
                reader = asyncio.StreamReader()
                reader.feed_data(f"{current} 123 {URL}{i}\n".encode())
                writer = Mock(spec=asyncio.StreamWriter)
                await handle(reader, writer)
                assert written(writer) == b"503\nDNS_NAME_NOT_FOUND\n"
        assert sleep.await_count == 2
        assert lookup.await_count == 5

    asyncio.run(exercise())
