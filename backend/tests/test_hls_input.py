"""HLS 备用输入的安全、候选与有序媒体读取离线验证。"""

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import h11
import pytest

from finintel.auth.hls_media import fetch_hls, hls_host, hls_reference
from finintel.auth.platform_credentials import Platform
from finintel.recording.hls_input import HlsInput, MediaPlaylist, fetch_resource, parse_playlist
from finintel.recording.media_progress import MediaStalled
from finintel.recording.preflight import PreflightBlocked

BASE = "https://edge.bilivideo.com/live/index.m3u8?fixture=1"
MEDIA = (
    b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:10\n"
    b"#EXTINF:6,\n10.ts\n#EXTINF:6,\n11.ts\n#EXT-X-ENDLIST\n"
)


@pytest.mark.parametrize(
    "url",
    [
        "http://edge.bilivideo.com/index.m3u8",
        "https://127.0.0.1/index.m3u8",
        "https://edge.bilivideo.com/../index.m3u8",
        "https://example.com:444/index.m3u8",
        "https://edge.bilivideo.com/index.txt",
        "https://edge.bilivideo.com/index.m3u8#x",
    ],
)
def test_rejects_unsafe_hls_resource(url: str) -> None:
    with pytest.raises(ValueError, match=r"HLS|FLV|PORT|IP_LITERAL"):
        hls_host(url, "bilibili")


def test_rejects_untrusted_or_encrypted_hls_references() -> None:
    with pytest.raises(ValueError, match="HLS 跨来源"):
        hls_reference(BASE, "https://unrelated.example/segment.ts", "bilibili")
    encrypted = MEDIA.replace(b"#EXTINF:6,", b'#EXT-X-KEY:METHOD=AES-128,URI="key"\n#EXTINF:6,', 1)
    with pytest.raises(PreflightBlocked, match="ACCESS_UNAVAILABLE"):
        parse_playlist(encrypted, BASE, "bilibili")


def test_hls_egress_rejects_private_dns_before_connecting() -> None:
    async def exercise() -> None:
        with patch("finintel.auth.bili_media._tcp_connection") as connect:
            with pytest.raises(ValueError, match="非公网"):
                await fetch_hls(
                    BASE, AsyncMock(return_value=("8.8.8.8", "127.0.0.1")), "123", "bilibili"
                )
            connect.assert_not_called()

    asyncio.run(exercise())


def test_hls_egress_never_returns_truncated_resource() -> None:
    async def exercise() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\nabc")
        reader.feed_eof()
        writer = Mock(spec=asyncio.StreamWriter)
        writer.get_extra_info.return_value = ("8.8.8.8", 443)
        writer.drain = AsyncMock()
        writer.wait_closed = AsyncMock()
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", return_value=(reader, writer)),
            pytest.raises(h11.RemoteProtocolError, match="peer closed connection"),
        ):
            await fetch_hls(BASE, AsyncMock(return_value=("8.8.8.8",)), "123", "bilibili")

    asyncio.run(exercise())


def test_hls_media_order_and_format() -> None:
    media = parse_playlist(MEDIA, BASE, "bilibili")
    assert isinstance(media, MediaPlaylist)
    assert media.sequence == 10
    assert media.format == "mpegts"
    assert media.urls == (
        "https://edge.bilivideo.com/live/10.ts",
        "https://edge.bilivideo.com/live/11.ts",
    )
    mp4 = MEDIA.replace(b"#EXTINF:6,", b'#EXT-X-MAP:URI="init.mp4"\n#EXTINF:6,', 1).replace(
        b".ts", b".m4s"
    )
    result = parse_playlist(mp4, BASE, "bilibili")
    assert isinstance(result, MediaPlaylist)
    assert result.format == "mp4"


def test_hls_complete_resource_delivery_does_not_wait_for_socket_shutdown() -> None:
    async def exercise() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(f"200\n{len(BASE)} {len(MEDIA)}\n{BASE}".encode() + MEDIA)
        writer = Mock(spec=asyncio.StreamWriter)
        writer.drain = AsyncMock()
        with patch("asyncio.open_unix_connection", return_value=(reader, writer)):
            result = await fetch_resource(Path("fixture"), uuid4(), "123", BASE, "bilibili")
        assert result == (BASE, MEDIA)
        writer.close.assert_called_once()
        writer.wait_closed.assert_not_called()

    asyncio.run(exercise())


def test_hls_cancelled_download_signals_egress_before_releasing_socket() -> None:
    async def exercise() -> None:
        reader = asyncio.StreamReader()
        writer = Mock(spec=asyncio.StreamWriter)
        requested = asyncio.Event()
        writer.drain = AsyncMock(side_effect=requested.set)
        writer.can_write_eof.return_value = True
        writer.write_eof.side_effect = reader.feed_eof
        with patch("asyncio.open_unix_connection", return_value=(reader, writer)):
            request = asyncio.create_task(
                fetch_resource(Path("fixture"), uuid4(), "123", BASE, "bilibili")
            )
            await requested.wait()
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        writer.write_eof.assert_called_once()
        writer.close.assert_called_once()

    asyncio.run(exercise())


def test_hls_segment_retry_preserves_order_without_duplicate_segments() -> None:
    async def exercise() -> None:
        first, second = b"G" + bytes(187), b"G" + b"b" * 187
        fetch = AsyncMock(
            side_effect=[(BASE, MEDIA), ConnectionError(), (BASE, first), (BASE, second)]
        )
        input_stream = HlsInput(BASE, "bilibili", fetch)
        assert await input_stream.probe() == "mpegts"
        assert [part async for part in input_stream.chunks(AsyncMock())] == [first, second]
        assert fetch.await_count == 4

    asyncio.run(exercise())


def test_hls_stalled_resource_cannot_reset_media_deadline() -> None:
    async def exercise() -> None:
        first = b"G" + bytes(187)

        async def fetch(url: str) -> tuple[str, bytes]:
            if url == BASE:
                return BASE, MEDIA
            if url.endswith("10.ts"):
                return url, first
            await asyncio.Event().wait()
            raise AssertionError("网络请求应被取消")

        stream = HlsInput(BASE, "bilibili", fetch)
        await stream.probe()
        assert stream.initial
        stream.initial = replace(stream.initial, target=0.01, durations=(0.01, 0.01))
        stream.warn = Mock()
        stream.recovered = AsyncMock()
        chunks = stream.chunks(AsyncMock())
        assert await anext(chunks) == first
        with pytest.raises(MediaStalled, match="HLS_MEDIA_STALLED"):
            await anext(chunks)
        assert stream.next_sequence == 11
        stream.warn.assert_called_once()
        stream.recovered.assert_not_awaited()
        diagnostics = stream.diagnostics()
        assert diagnostics["hls_stall_phase"] == "SEGMENT"
        assert diagnostics["hls_warning_count"] == 1
        assert diagnostics["hls_budget_ms"] == 45

    with patch("finintel.recording.hls_input.MEDIA_IDLE_SECONDS", 0.03):
        asyncio.run(exercise())


@pytest.mark.parametrize(
    ("platform", "base"),
    [("bilibili", BASE), ("douyin", "https://pull-flv-x.douyincdn.com/live/a.m3u8?fixture=1")],
)
def test_hls_delayed_playlist_and_segment_preserve_both_sides(
    platform: Platform, base: str
) -> None:
    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        start = now = loop.time()
        initial = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:10\n#EXTINF:2,\n10.ts\n"
        refreshed = initial + b"#EXTINF:2,\n11.ts\n#EXT-X-ENDLIST\n"
        first, second = b"G" + bytes(187), b"G" + b"b" * 187
        events: list[str] = []

        async def advance(delay: float) -> None:
            nonlocal now
            now += delay

        async def fetch(url: str) -> tuple[str, bytes]:
            if url == base:
                return url, initial if now - start < 8 else refreshed
            if url.endswith("10.ts"):
                return url, first
            assert url.endswith("11.ts")
            # 清单迟到 8 秒时旧期限已经触发，第二片下载继续占用 5 秒。
            await advance(5)
            return url, second

        async def recovered() -> None:
            events.append("recovered")

        stream = HlsInput(base, platform, fetch)
        stream.warn = lambda: events.append("warn")
        stream.recovered = recovered
        with patch.object(loop, "time", lambda: now), patch("asyncio.sleep", advance):
            await stream.probe()
            chunks = stream.chunks(AsyncMock())
            assert await anext(chunks) == first
            assert await anext(chunks) == second
            events.append("written")
            assert now - start == 13
            assert [part async for part in chunks] == []
            assert events == ["warn", "written", "recovered"]
            assert stream.next_sequence == 12
            assert stream.diagnostics()["hls_warning_count"] == 1

    asyncio.run(exercise())


def test_hls_repeated_playlist_has_bounded_deadline_and_separate_diagnostic() -> None:
    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        start = now = loop.time()
        listing = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:10\n#EXTINF:2,\n10.ts\n"
        first = b"G" + bytes(187)

        async def advance(delay: float) -> None:
            nonlocal now
            now += delay

        async def fetch(url: str) -> tuple[str, bytes]:
            if url == BASE:
                return url, listing
            return url, first

        stream = HlsInput(BASE, "bilibili", fetch)
        stream.warn = Mock()
        with patch.object(loop, "time", lambda: now), patch("asyncio.sleep", advance):
            await stream.probe()
            chunks = stream.chunks(AsyncMock())
            assert await anext(chunks) == first
            with pytest.raises(MediaStalled, match="HLS_MEDIA_STALLED"):
                await anext(chunks)
            assert now - start == 12
            stream.warn.assert_called_once()
            assert stream.diagnostics() == {
                "hls_stall_phase": "PLAYLIST_UNCHANGED",
                "hls_idle_ms": 12000,
                "hls_budget_ms": 12000,
                "hls_playlist_repeats": 11,
                "hls_next_sequence": 11,
                "hls_warning_count": 1,
            }

    asyncio.run(exercise())


def test_same_playlist_resume_skips_previously_committed_segments() -> None:
    async def exercise() -> None:
        second = b"G" + b"b" * 187
        initial = HlsInput(BASE, "bilibili", AsyncMock(return_value=(BASE, MEDIA)))
        await initial.probe()
        initial.next_sequence = 11
        previous = initial.boundary()
        refreshed = BASE.replace("fixture=1", "fixture=2")
        fetch = AsyncMock(side_effect=[(refreshed, MEDIA), (refreshed, second)])
        resumed = HlsInput(refreshed, "bilibili", fetch, previous)
        assert await resumed.probe() == "mpegts"
        assert [piece async for piece in resumed.chunks(AsyncMock())] == [second]
        assert fetch.await_args_list[1].args[0].endswith("/11.ts")
        boundary = resumed.boundary()
        assert boundary is not None
        assert boundary["first_sequence"] == 11
        exhausted = HlsInput(
            refreshed, "bilibili", AsyncMock(return_value=(refreshed, MEDIA)), resumed.boundary()
        )
        with pytest.raises(ValueError, match="没有新的未录制分片"):
            await exhausted.probe()

    asyncio.run(exercise())


@pytest.mark.parametrize("format_name", ["mpegts", "mp4"])
def test_hls_same_run_refresh_preserves_sequence_and_init(format_name: str) -> None:
    async def exercise() -> None:
        listing = MEDIA
        init = b"fixture-init"
        first, second = b"G" + bytes(187), b"G" + b"b" * 187
        prefix = []
        if format_name == "mp4":
            listing = listing.replace(
                b"#EXTINF:6,", b'#EXT-X-MAP:URI="init.mp4"\n#EXTINF:6,', 1
            ).replace(b".ts", b".m4s")
            prefix = [init]
        old = HlsInput(
            BASE,
            "bilibili",
            AsyncMock(
                side_effect=[
                    (BASE, listing),
                    *((BASE, p) for p in prefix),
                    (BASE, first),
                    ConnectionError(),
                    ConnectionError(),
                    ConnectionError(),
                ]
            ),
        )
        assert await old.probe() == format_name
        pieces = old.chunks(AsyncMock())
        captured = [await anext(pieces) for _ in range(len(prefix) + 1)]
        with pytest.raises(ConnectionError):
            await anext(pieces)
        assert captured == [*prefix, first]
        refreshed = BASE.replace("fixture=1", "fixture=2")
        new = HlsInput(
            refreshed,
            "bilibili",
            AsyncMock(
                side_effect=[
                    (refreshed, listing),
                    *((refreshed, p) for p in prefix),
                    (refreshed, second),
                ]
            ),
            old.boundary(),
        )
        await new.probe()
        assert new.continues(old)
        assert [p async for p in new.chunks(AsyncMock(), prior=old)] == [second]
        boundary = new.boundary()
        assert boundary is not None
        assert boundary["first_sequence"] == 10
        assert boundary["next_sequence"] == 12

    asyncio.run(exercise())


def test_hls_discontinuity_preserves_both_sides_for_separate_recording_runs() -> None:
    async def exercise() -> None:
        listing = MEDIA.replace(b"10.ts\n", b"10.ts\n#EXT-X-DISCONTINUITY\n")
        first, second = b"G" + bytes(187), b"G" + b"b" * 187
        before = HlsInput(BASE, "bilibili", AsyncMock(side_effect=[(BASE, listing), (BASE, first)]))
        await before.probe()
        pieces = before.chunks(AsyncMock())
        assert await anext(pieces) == first
        with pytest.raises(ValueError, match="时间轴切换"):
            await anext(pieces)
        after = HlsInput(
            BASE,
            "bilibili",
            AsyncMock(side_effect=[(BASE, listing), (BASE, second)]),
            before.boundary(),
        )
        await after.probe()
        assert [piece async for piece in after.chunks(AsyncMock())] == [second]
        boundary = after.boundary()
        assert boundary is not None
        assert boundary["first_discontinuity"] is True

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("ready", "target", "delivery", "expected"),
    [
        (True, 5, 4, 10),
        (False, 5, 4, 12.5),
        (True, 6, 5, 15),
        (True, 2, 2, 8),
        (True, 5, 0, 12.5),
        (True, 5, 7, 12.5),
    ],
)
def test_hls_fast_playlist_handoff_needs_stable_media_and_ready_flv(
    ready: bool, target: int, delivery: int, expected: float
) -> None:
    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        listing = (
            f"#EXTM3U\n#EXT-X-TARGETDURATION:{target}\n#EXT-X-MEDIA-SEQUENCE:10\n"
            + "".join(f"#EXTINF:{target},\n{i}.ts\n" for i in range(10, 15))
        ).encode()

        async def advance(delay: float) -> None:
            nonlocal now
            now += delay

        async def fetch(url: str) -> tuple[str, bytes]:
            if url == BASE:
                return url, listing
            await advance(delivery)
            return url, b"G" + bytes(187)

        stream = HlsInput(BASE, "bilibili", fetch)
        stream.warn = Mock()
        stream.standby_ready = lambda: ready
        with patch.object(loop, "time", lambda: now), patch("asyncio.sleep", advance):
            await stream.probe()
            chunks = stream.chunks(AsyncMock())
            for _ in range(5):
                await anext(chunks)
            last = now
            with pytest.raises(MediaStalled):
                await anext(chunks)
            assert now - last == pytest.approx(expected)
            assert stream.diagnostics()["hls_budget_ms"] == round(expected * 1000)
            assert stream.next_sequence == 15

    asyncio.run(exercise())


def test_blocked_playlist_is_cancelled_at_early_deadline_only_with_standby() -> None:
    from finintel.recording.hls_input import _HlsProgress

    async def exercise() -> None:
        listing = b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:10\n#EXTINF:1,\n10.ts\n"
        waiting = False
        original = _HlsProgress.start

        def short_window(self: _HlsProgress, now: float, target: float) -> None:
            original(self, now, target)
            self.early_at = now + 0.06
            self.warning_at = now + 0.01

        async def fetch(url: str) -> tuple[str, bytes]:
            nonlocal waiting
            if url != BASE:
                return url, b"G" + bytes(187)
            if waiting:
                await asyncio.Event().wait()
            waiting = True
            return url, listing

        stream = HlsInput(BASE, "bilibili", fetch)
        stream.warn = Mock()
        stream.standby_ready = lambda: True
        with (
            patch.object(_HlsProgress, "start", short_window),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            await stream.probe()
            chunks = stream.chunks(AsyncMock())
            await anext(chunks)
            async with asyncio.timeout(1):
                with pytest.raises(MediaStalled):
                    await anext(chunks)
            assert stream.diagnostics()["hls_stall_phase"] == "PLAYLIST"
            stream.warn.assert_called_once()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("platform", "base"),
    [("bilibili", BASE), ("douyin", "https://pull-flv-x.douyincdn.com/live/a.m3u8?fixture=1")],
)
@pytest.mark.parametrize("recovered", [True, False])
def test_hung_playlist_reopens_once_before_handoff_without_skipping(
    platform: Platform, base: str, recovered: bool
) -> None:
    from finintel.recording.hls_input import _HlsProgress

    async def exercise() -> None:
        first, second = b"G" + b"a" * 187, b"G" + b"b" * 187
        initial = MEDIA.split(b"#EXTINF:6,\n11.ts")[0]
        original = _HlsProgress.start
        opened = 0
        released = 0
        media: list[str] = []

        def short_window(self: _HlsProgress, now: float, target: float) -> None:
            original(self, now, target)
            self.playlist_wait = 0.03
            self.deadline = self.early_at = now + 1.7

        async def fetch(url: str) -> tuple[str, bytes]:
            nonlocal opened, released
            if url != base:
                media.append(url.split("/")[-1])
                return url, first if url.endswith("10.ts") else second
            opened += 1
            if opened == 1:
                return url, initial
            if opened == 3:
                assert released == 1
                if recovered:
                    return url, MEDIA
            try:
                await asyncio.Event().wait()
                raise AssertionError("应取消阻塞的清单请求")
            finally:
                released += 1

        source = HlsInput(base, platform, fetch)
        source.warn = Mock()
        source.recovered = AsyncMock()
        source.standby_ready = lambda: True
        with patch.object(_HlsProgress, "start", short_window):
            await source.probe()
            stream = source.chunks(AsyncMock())
            assert await anext(stream) == first
            # 仅加速轮询等待，真实 asyncio 定时器仍能取消挂起请求。
            with patch("asyncio.sleep", new_callable=AsyncMock):
                if recovered:
                    assert await anext(stream) == second
                    assert [p async for p in stream] == []
                    assert media == ["10.ts", "11.ts"]
                    assert source.next_sequence == 12
                    source.recovered.assert_awaited_once()
                else:
                    with pytest.raises(MediaStalled):
                        await anext(stream)
                    assert media == ["10.ts"]
                    assert source.next_sequence == 11
                    assert released == 2
                    source.recovered.assert_not_awaited()
                    with pytest.raises(MediaStalled):
                        source.refresh_deadline()
        assert opened == 3
        assert source.diagnostics()["hls_playlist_retries"] == 1
        source.warn.assert_called_once()

    asyncio.run(exercise())
