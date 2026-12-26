"""单次媒体出口的拒绝路径，禁止网络。"""

import asyncio
from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch

import pytest

from finintel.auth.bili_media import RedirectRejected, _redirect, media_host, relay
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionBlocked
from finintel.config.models import RuntimeConfig
from finintel.recording.bili_trial import (
    EOF_RECHECK_SECONDS,
    EOF_RECHECK_WAIT_SECONDS,
    flv_chunks,
    stop_reason,
)
from finintel.recording.preflight import PreflightBlocked


@pytest.mark.parametrize(
    "host",
    [
        "x.bilivideo.com:443",
        "bad@x.bilivideo.com",
        "127.0.0.1",
        "x.bilivideo.com#",
    ],
)
def test_forbidden_host(host: str) -> None:
    with pytest.raises(ValueError, match=r"媒体地址|官方 FLV|PORT|USERINFO|IP_LITERAL"):
        media_host("https://" + host + "/abc.flv?key=fixture")


def test_mixed_addresses() -> None:
    with (
        patch("finintel.auth.bili_media._tcp_connection") as connect,
        pytest.raises(OSError, match="非公网"),
    ):
        asyncio.run(
            relay(
                "https://cdn.bilivideo.com/live.flv?key=fixture",
                AsyncMock(return_value=("8.8.8.8", "127.0.0.1")),
                AsyncMock(),
                room="123",
            )
        )
    connect.assert_not_called()


@pytest.mark.parametrize(
    ("platform", "host"),
    [
        ("douyin", host)
        for host in (
            "bad_host.douyincdn.com",
            "-bad.douyincdn.com",
            "bad-.douyincdn.com",
            "a" * 64 + ".douyincdn.com",
            "a..douyincdn.com",
            "edge.123",
        )
    ]
    + [
        ("bilibili", host)
        for host in (
            "bad_host.bilivideo.com",
            "-bad.bilivideo.com",
            "bad-.bilivideo.com",
            "a" * 64 + ".bilivideo.com",
            "a..bilivideo.com",
            "edge.123",
        )
    ],
)
@pytest.mark.parametrize("automatic", [False, True])
def test_host_labels_reach_dns_public_guard(platform: Platform, host: str, automatic: bool) -> None:
    """去掉标签语法限制后，非公网解析结果仍在连接前拒绝。"""
    with (
        patch("finintel.auth.bili_media._tcp_connection") as connect,
        pytest.raises(OSError, match="非公网"),
    ):
        asyncio.run(
            relay(
                f"https://{host}/live/a.flv?key=fixture",
                AsyncMock(return_value=("127.0.0.1",)),
                AsyncMock(),
                room="123",
                platform=platform,
                continuous=True,
                trusted_cdn=automatic,
            )
        )
    connect.assert_not_called()


def test_trusted_redirect_normalizes_root_dot_and_platform_host_rules() -> None:
    import h11

    root_dot = h11.Response(
        status_code=302,
        headers=[(b"location", b"https://video.edge.example./live/a.flv?k=1")],
    )
    assert (
        _redirect(root_dot, "pull-flv-f5.douyincdn.com", "douyin", trusted_cdn=True)
        == "https://video.edge.example/live/a.flv?k=1"
    )

    # 两个平台的受信来源链都交由 DNS、证书和对端校验，不再套用标签规则。
    platform: Platform
    for platform, host in (
        ("douyin", "pull-flv-f5.douyincdn.com"),
        ("bilibili", "cdn.bilivideo.com"),
    ):
        for location in (
            b"https://bad_host.edge.example/live/a.flv?k=1",
            b"https://-bad.edge.example/live/a.flv?k=1",
            b"https://a..edge.example/live/a.flv?k=1",
            b"https://edge.123/live/a.flv?k=1",
        ):
            response = h11.Response(status_code=302, headers=[(b"location", location)])
            assert _redirect(
                response, host, platform, trusted_cdn=True
            ) == location.decode().rstrip(".")

        port = h11.Response(
            status_code=302,
            headers=[(b"location", b"https://edge.example:8443/live/a.flv?k=1")],
        )
        with pytest.raises(RedirectRejected, match=r"^PORT$"):
            _redirect(port, host, platform, trusted_cdn=True)


def test_encrypted_tag() -> None:
    async def check() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(bytes([41]) + bytes(10))
        chunks = flv_chunks(reader, AsyncMock())
        await anext(chunks)
        with pytest.raises(ValueError, match="FLV 标签"):
            await anext(chunks)

    asyncio.run(check())


def test_eof_recheck_keeps_recording_deadlines_independent_of_live_probes() -> None:
    assert EOF_RECHECK_SECONDS == 8.0
    assert EOF_RECHECK_WAIT_SECONDS == 24.0


@pytest.mark.parametrize("has_tag_header", [False, True])
def test_flv_eof_distinguishes_tag_boundary_from_missing_payload(has_tag_header: bool) -> None:
    from finintel.recording.bili_trial import FlvBoundaryEOF, flv_tags

    async def check() -> None:
        reader = asyncio.StreamReader()
        if has_tag_header:
            reader.feed_data(bytes([9, 0, 0, 1]) + bytes(7))
        reader.feed_eof()
        with pytest.raises(asyncio.IncompleteReadError) as error:
            await anext(flv_tags(reader, AsyncMock(), continuous=True))
        assert isinstance(error.value, FlvBoundaryEOF) is not has_tag_header

    asyncio.run(check())


def test_flv_open_connection_without_media_triggers_shared_stall() -> None:
    from finintel.recording.bili_trial import flv_tags
    from finintel.recording.media_progress import MediaStalled
    from test_flv_continuity import tag

    async def exercise() -> None:
        reader = asyncio.StreamReader()
        valid = tag(9, 0, b"\x17\x01\x00\x00\x00frame")
        reader.feed_data(valid)
        stream = flv_tags(reader, AsyncMock(), continuous=True)
        assert await anext(stream) == valid
        # Keep TCP open and send script metadata; it cannot extend the media deadline.
        reader.feed_data(tag(18, 1, b"metadata"))
        assert await anext(stream) != valid
        with pytest.raises(MediaStalled, match="FLV_MEDIA_STALLED"):
            await anext(stream)

    with patch("finintel.recording.bili_trial.MEDIA_IDLE_SECONDS", 0.03):
        asyncio.run(exercise())


def test_flv_warning_preserves_partial_tag_when_media_recovers() -> None:
    from finintel.recording.bili_trial import flv_tags
    from test_flv_continuity import tag

    async def exercise() -> None:
        reader = asyncio.StreamReader()
        warned = asyncio.Event()
        recovered = AsyncMock()
        video = tag(9, 20, b"\x17\x01\x00\x00\x00frame")
        reader.feed_data(video[:14])
        stream = flv_tags(
            reader, AsyncMock(), continuous=True, warn=warned.set, recovered=recovered
        )
        assert isinstance(stream, AsyncGenerator)
        pending = asyncio.ensure_future(anext(stream))
        await asyncio.wait_for(warned.wait(), 1)
        assert not pending.done()
        reader.feed_data(video[14:])
        assert await pending == video
        recovered.assert_awaited_once()
        await stream.aclose()

    with patch("finintel.recording.bili_trial.MEDIA_IDLE_SECONDS", 0.2):
        asyncio.run(exercise())


def test_adaptive_media_deadline_and_duplicate_timestamp() -> None:
    from finintel.recording.media_progress import MediaProgress

    progress = MediaProgress(0, 8, 15)
    assert progress.deadline() == 8
    for index in range(1, 12):
        progress.observe("video", index, index / 10)
        progress.observe("audio", index, index / 10)
    assert progress.deadline() == pytest.approx(5.1)
    assert progress.warning_at() == pytest.approx(3.1)
    progress.observe("video", 11, 3.0)
    assert progress.deadline() == pytest.approx(5.1)
    # 活动音轨持续到达时，冻结的视频轨仍会在自己的 8 秒失新期限触发换线。
    for index in range(12, 80):
        progress.observe("audio", index, index / 10)
    assert progress.deadline() == pytest.approx(9.1)
    progress.observe("audio", 80, 11.0)
    # 单轨已失新，其他轨道较大的抖动不能推迟失效判定。
    assert progress.deadline() == pytest.approx(9.1)


def test_trial_mode() -> None:
    assert RuntimeConfig(mode="bili_trial", capture_enabled=True).capture_enabled
    with pytest.raises(ValueError, match="必须显式使用对应运行模式"):
        RuntimeConfig(capture_enabled=True)
    with pytest.raises(ValueError, match="必须显式使用对应运行模式"):
        RuntimeConfig(mode="bili_trial", capture_enabled=True, paid_calls_enabled=True)


@pytest.mark.parametrize("status", [403, 302, 200])
def test_media_response(status: int, caplog: pytest.LogCaptureFixture) -> None:
    """只输出固定状态码。不能把拒绝页当成视频，也不能跟随非法跳转。"""
    from unittest.mock import Mock

    async def check() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(
            f"HTTP/1.1 {status} Denied\r\n"
            "Location: https://invalid.example/\r\n"
            "Content-Length: 6\r\n\r\ndenied".encode()
        )
        reader.feed_eof()
        writer = Mock(spec=asyncio.StreamWriter)
        writer.get_extra_info.return_value = ("8.8.8.8", 443)
        client = Mock(spec=asyncio.StreamWriter)
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", return_value=(reader, writer)) as connect,
        ):
            await relay(
                "https://cdn.bilivideo.com/live.flv?key=private_fixture",
                AsyncMock(return_value=("8.8.8.8",)),
                client,
                room="123",
            )
            connect.assert_awaited_once()
        sent = b"".join(c.args[0] for c in writer.write.call_args_list)
        assert b"Referer: https://live.bilibili.com/123\r\n" in sent
        assert b"Origin: https://live.bilibili.com\r\n" in sent
        assert b"Cookie:" not in sent
        assert b"Authorization:" not in sent
        if status == 200:
            assert b"".join(c.args[0] for c in client.write.call_args_list) == b"200\ndenied"
        elif status == 403:
            client.write.assert_called_once_with(b"403\n")
        else:
            client.write.assert_called_once_with(b"302\n")
        writer.close.assert_called_once()
        if status != 200:
            assert f"HTTP {status}" in caplog.text
        assert "private_fixture" not in caplog.text
        assert "invalid.example" not in caplog.text

    asyncio.run(check())


def test_direct_capture_is_explicit_and_single_session() -> None:
    from uuid import uuid4

    from finintel.auth.bili_media import direct_capture

    scope = uuid4()
    env = {"BILI_CONTINUOUS_SESSION": str(scope)}
    assert not direct_capture(scope, {})
    assert direct_capture(scope, env)
    with pytest.raises(ValueError, match="范围冲突"):
        direct_capture(uuid4(), env)
    reviewed = {**env, "BILI_REVIEWED_RUN": str(uuid4())}
    assert direct_capture(scope, reviewed)
    with pytest.raises(ValueError, match="范围冲突"):
        direct_capture(scope, {**reviewed, "BILI_NEXT_AFTER": str(uuid4())})
    for key in ("BILI_CONTINUE_FROM", "BILI_REJECTED_PREFLIGHT"):
        with pytest.raises(ValueError, match="范围冲突"):
            direct_capture(scope, {**env, key: str(uuid4())})


@pytest.mark.parametrize("case", ["ok", "private", "loop", "denied", "limit", "duplicate"])
def test_media_redirect(case: str) -> None:
    from unittest.mock import Mock

    async def check() -> None:
        client = Mock(spec=asyncio.StreamWriter)
        peers = []
        for i in range(4):
            reader = asyncio.StreamReader()
            location = f"https://cdn{i + 1}.bilivideo.com/live.flv?new={i}"
            if case == "loop":
                location = "/live.flv?initial=secret"
            headers = f"Location: {location}\r\n" * (2 if case == "duplicate" else 1)
            if i == 1 and case in ("ok", "denied"):
                status = 200 if case == "ok" else 403
                raw = f"HTTP/1.1 {status} Response\r\nContent-Length: 3\r\n\r\nFLV"
            else:
                raw = f"HTTP/1.1 302 Found\r\n{headers}Content-Length: 3\r\n\r\nbad"
            reader.feed_data(raw.encode())
            reader.feed_eof()
            writer = Mock(spec=asyncio.StreamWriter)
            writer.get_extra_info.return_value = ("8.8.8.8", 443)
            peers.append((reader, writer))
        resolve = AsyncMock(
            side_effect=[
                ("8.8.8.8",),
                ("127.0.0.1" if case == "private" else "8.8.8.8",),
                ("8.8.8.8",),
                ("8.8.8.8",),
            ]
        )
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", side_effect=peers) as connect,
        ):
            task = relay(
                "https://cdn0.bilivideo.com/live.flv?initial=secret",
                resolve,
                client,
                room="123",
                continuous=True,
            )
            if case in ("loop", "limit"):
                with pytest.raises(ValueError, match="重定向"):
                    await task
            elif case == "private":
                with pytest.raises(OSError, match="非公网"):
                    await task
            else:
                await task
        assert connect.await_count == {"limit": 4, "ok": 2, "denied": 2}.get(case, 1)
        data = b"".join(c.args[0] for c in client.write.call_args_list)
        assert data == {
            "ok": b"200\nFLV",
            "denied": b"403\n",
            "duplicate": b"302\n",
            "loop": b"302\n",
            "limit": b"302\n",
        }.get(case, b"")
        for i in range(connect.await_count):
            peers[i][1].close.assert_called_once()
            assert connect.await_args_list[i].kwargs["server_hostname"] == f"cdn{i}.bilivideo.com"
            if i:
                sent = peers[i][1].write.call_args_list[0].args[0]
                assert b"secret" not in sent
                assert b"Cookie:" not in sent

    asyncio.run(check())


@pytest.mark.parametrize(
    ("exc", "reason", "retry"),
    [
        (ConnectionResetError(), "NETWORK", True),
        (TimeoutError(), "TIMEOUT", True),
        (asyncio.IncompleteReadError(b"", 4), "STREAM_ENDED", True),
        (PreflightBlocked("STATUS_STALE"), "STATUS_STALE", True),
        (PreflightBlocked("TARGET_STALE"), "TARGET_CHANGED", False),
        (PreflightBlocked("OFFLINE"), "OFFLINE", False),
        (SessionBlocked("UNKNOWN"), "AUTH_UNKNOWN", True),
        (SessionBlocked("EXPIRED"), "AUTH_BLOCKED", False),
        (SessionBlocked("PERMISSION_DENIED"), "AUTH_BLOCKED", False),
    ],
)
def test_safe_retry(exc: Exception, reason: str, retry: bool) -> None:
    assert stop_reason(exc) == (reason, retry)


@pytest.mark.parametrize(
    ("location", "result"),
    [
        ("HTTPS://CDN.BILIVIDEO.COM:443/a.flv?k=1", "https://cdn.bilivideo.com/a.flv?k=1"),
        ("//cdn.bilivideo.com:443/a.flv?k=1", "https://cdn.bilivideo.com/a.flv?k=1"),
        ("/live.1/a~1.b.flv?k=1", "https://abc.bilivideo.com/live.1/a~1.b.flv?k=1"),
        ("/a/%2e%2e/a.flv?k=1", "PATH_ESCAPE"),
        ("/a.flv/m3u8?k=1", "PATH_FLV_TRAILING"),
        ("./new.flv?k=1", "https://abc.bilivideo.com/d/new.flv?k=1"),
        ("new.flv?k=1", "https://abc.bilivideo.com/d/new.flv?k=1"),
        ("?key=2", "https://abc.bilivideo.com/d/old.flv?key=2"),
        ("http://abc.bilivideo.com/a.flv?k=1", "SCHEME"),
        ("https://cdn.bilivideo.com:8443/a.flv?k=1", "PORT"),
        (
            "https://cdn.bilivideo.com.evil.example/a.flv?k=1",
            "https://cdn.bilivideo.com.evil.example/a.flv?k=1",
        ),
        ("https://x@cdn.bilivideo.com/a.flv?k=1", "USERINFO"),
        ("https://a.b.bilivideo.com/a.flv?k=1", "https://a.b.bilivideo.com/a.flv?k=1"),
        ("https://-cdn.bilivideo.com/a.flv?k=1", "https://-cdn.bilivideo.com/a.flv?k=1"),
        ("../a.flv?k=1", "PATH_DOT"),
        ("//abc.bilivideo.com/a.flv", "QUERY"),
        ("//abc.bilivideo.com/a.m3u8?k=1", "PATH_SUFFIX"),
        ("/a.flv?key=1#other", "FORMAT"),
        ("//[invalid/a.flv?k=1", "AUTHORITY"),
    ],
)
def test_bili_location(location: str, result: str) -> None:
    import h11

    from finintel.auth.bili_media import RedirectRejected, _redirect

    response = h11.Response(status_code=302, headers=[(b"location", location.encode())])
    if result.startswith("https:"):
        assert _redirect(response, "abc.bilivideo.com", path="/d/old.flv") == result
    else:
        with pytest.raises(RedirectRejected, match=f"^{result}$"):
            _redirect(response, "abc.bilivideo.com", path="/d/old.flv")


def test_gateway_network_failure() -> None:
    from unittest.mock import Mock

    async def check() -> None:
        client = Mock(spec=asyncio.StreamWriter)
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", side_effect=TimeoutError),
        ):
            await relay(
                "https://cdn.bilivideo.com/live.flv?key=fixture",
                AsyncMock(return_value=("8.8.8.8",)),
                client,
                room="123",
            )
        client.write.assert_called_once_with(b"503\n")

    asyncio.run(check())


def test_bili_auto_serial_connections() -> None:
    import tempfile
    from pathlib import Path
    from uuid import uuid4

    from finintel.auth.bili_media import serve_media

    async def check() -> None:
        scope = uuid4()
        with (
            tempfile.TemporaryDirectory() as root,
            patch("finintel.auth.bili_media.relay", new_callable=AsyncMock) as relay_mock,
        ):
            path = Path(root) / "budget.sock"
            async with await serve_media(path, AsyncMock(), None, continuous=True):
                for _ in range(6):
                    reader, writer = await asyncio.open_unix_connection(path)
                    writer.write(f"{scope} 123 https://cdn.bilivideo.com/live.flv?k=1\n".encode())
                    await writer.drain()
                    assert await reader.read() == b""
                    writer.close()
                    await writer.wait_closed()
                assert relay_mock.await_count == 6

    asyncio.run(check())


@pytest.mark.parametrize(
    ("platform", "status"),
    [("bilibili", code) for code in (301, 302, 303, 307, 308)] + [("douyin", 302)],
)
@pytest.mark.parametrize("private", [True, False])
def test_platform_cdn_chain(platform: Platform, status: int, private: bool) -> None:
    """可信 API 和跳转都可换 CDN，每跳独立解析、固定公网连接，不转发上跳签名。"""
    from unittest.mock import Mock

    async def check() -> None:
        folder = "live.1" if platform == "bilibili" else "live"
        first_host = "first.media.example" if platform == "bilibili" else "stream.node.example"
        edge_host = "a.edge.example" if platform == "bilibili" else "b.cdn.example"
        origin = (
            "https://live.bilibili.com" if platform == "bilibili" else "https://live.douyin.com"
        )
        first, second = asyncio.StreamReader(), asyncio.StreamReader()
        first.feed_data(
            f"HTTP/1.1 {status} Found\r\nLocation: //{edge_host}/{folder}/test.flv?new=1\r\n"
            "Content-Length: 0\r\n\r\n".encode()
        )
        second.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nFLV")
        first.feed_eof()
        second.feed_eof()
        upstream, edge, client = (Mock(spec=asyncio.StreamWriter) for _ in range(3))
        upstream.get_extra_info.return_value = ("8.8.8.8", 443)
        edge.get_extra_info.return_value = ("1.1.1.1", 443)
        resolve = AsyncMock(
            side_effect=[("8.8.8.8",), ("1.1.1.1", "169.254.169.254") if private else ("1.1.1.1",)]
        )
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()) as tcp,
            patch(
                "asyncio.open_connection", side_effect=[(first, upstream), (second, edge)]
            ) as connect,
        ):
            task = relay(
                f"https://{first_host}/live.flv?initial=secret",
                resolve,
                client,
                room="123",
                continuous=True,
                platform=platform,
                trusted_cdn=True,
            )
            if private:
                with pytest.raises(OSError, match="非公网"):
                    await task
                assert connect.await_count == 1
                client.write.assert_not_called()
                return
            await task
            assert connect.await_count == 2
            assert connect.await_args
            assert tcp.await_args is not None
            assert tcp.await_args.args == ("1.1.1.1",)
            assert connect.await_args.kwargs["sock"] is tcp.return_value
            assert connect.await_args.kwargs["server_hostname"] == edge_host
            assert [call.args[0] for call in resolve.await_args_list] == [first_host, edge_host]
            sent = b"".join(c.args[0] for c in edge.write.call_args_list)
            assert f"GET /{folder}/test.flv?new=1 HTTP/1.1".encode() in sent
            assert f"Host: {edge_host}\r\n".encode() in sent
            if platform == "bilibili":
                assert f"Origin: {origin}\r\n".encode() in sent
                assert f"Referer: {origin}/123\r\n".encode() in sent
            else:
                assert b"Mobile Safari/537.36" in sent
                assert b"Origin:" not in sent
                assert b"Referer:" not in sent
            assert first_host.encode() not in sent
            assert all(k not in sent.lower() for k in (b"secret", b"cookie:", b"authorization:"))
            assert b"".join(c.args[0] for c in client.write.call_args_list) == b"200\nFLV"

    asyncio.run(check())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_media_uses_next_verified_address_after_connection_failure(platform: Platform) -> None:
    from unittest.mock import Mock

    async def check() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nFLV")
        reader.feed_eof()
        writer, client = (Mock(spec=asyncio.StreamWriter) for _ in range(2))
        writer.get_extra_info.return_value = ("1.1.1.1", 443)
        resolver = AsyncMock(return_value=("8.8.8.8", "1.1.1.1"))
        with (
            patch("finintel.auth.bili_media._tcp_connection", side_effect=[Mock(), Mock()]) as tcp,
            patch(
                "asyncio.open_connection", side_effect=[ConnectionResetError(), (reader, writer)]
            ) as connect,
        ):
            await relay(
                "https://edge.example/live/a.flv?fixture=1",
                resolver,
                client,
                room="123",
                platform=platform,
                continuous=True,
                trusted_cdn=True,
            )
        assert [call.args for call in tcp.await_args_list] == [("8.8.8.8",), ("1.1.1.1",)]
        assert connect.await_count == 2
        assert all(
            call.kwargs["server_hostname"] == "edge.example" for call in connect.await_args_list
        )
        resolver.assert_awaited_once_with("edge.example")
        assert b"".join(call.args[0] for call in client.write.call_args_list) == b"200\nFLV"

    asyncio.run(check())
