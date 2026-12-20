"""HLS 备用输入的安全、候选与有序媒体读取离线验证。"""

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import h11
import pytest

from finintel.auth.bili_media import serve_media
from finintel.auth.hls_media import fetch_hls, hls_host, hls_reference
from finintel.auth.platform_credentials import Platform
from finintel.recording.hls_input import (
    HlsInput,
    HlsNetworkFailure,
    MediaPlaylist,
    fetch_resource,
    parse_playlist,
)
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


def test_cross_domain_hls_still_rejects_encrypted_playlists() -> None:
    target = "https://unrelated.example/segment.ts"
    assert hls_reference(BASE, target, "bilibili") == target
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
        assert boundary["media_duration_ms"] == 6000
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
        assert boundary["media_duration_ms"] == 12000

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
        interrupted = before.boundary()
        assert interrupted is not None
        assert interrupted["endlist_consumed"] is False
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
        assert boundary["endlist_consumed"] is True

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


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("has_data", [False, True])
def test_short_segment_egress_releases_stuck_headers_but_keeps_slow_body(
    platform: Platform, has_data: bool
) -> None:
    async def exercise() -> None:
        scope = uuid4()
        url = "https://edge.example/live/36.ts?sign=private_fixture"
        origin = asyncio.StreamReader()
        origin.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\n")
        if has_data:
            origin.feed_data(b"a")
            asyncio.get_running_loop().call_later(0.08, origin.feed_data, b"bc")
        upstream = Mock(spec=asyncio.StreamWriter)
        upstream.drain = AsyncMock()
        request, response = asyncio.StreamReader(), asyncio.StreamReader()
        sink = Mock(spec=asyncio.StreamWriter)
        sink.write.side_effect = response.feed_data
        sink.close.side_effect = response.feed_eof
        client = Mock(spec=asyncio.StreamWriter)
        client.write.side_effect = request.feed_data
        with (
            patch("asyncio.start_unix_server", return_value=AsyncMock()) as start,
            patch("asyncio.open_unix_connection", return_value=(response, client)),
            patch("finintel.auth.hls_media.SEGMENT_FIRST_BYTE_SECONDS", 0.03),
            patch("finintel.auth.hls_media.connect_media_tls", return_value=(origin, upstream)),
        ):
            await serve_media(
                Mock(spec=Path), AsyncMock(), None, continuous=True, platform=platform
            )
            assert start.await_args
            task = asyncio.create_task(start.await_args.args[0](request, sink))
            if has_data:
                assert await fetch_resource(
                    Path("fixture"), scope, "123", url, platform, short_segment=True
                ) == (url, b"abc")
            else:
                with pytest.raises(HlsNetworkFailure, match=r"^HLS_FIRST_BYTE_TIMEOUT$"):
                    await fetch_resource(
                        Path("fixture"), scope, "123", url, platform, short_segment=True
                    )
                upstream.close.assert_called_once()
            await task
        client.write.assert_called_once_with(f"{scope} 123 HLS_SHORT {url}\n".encode())
        upstream.close.assert_called_once()

    asyncio.run(asyncio.wait_for(exercise(), timeout=1))


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (b"404\n", "RESOURCE_NOT_FOUND"),
        (b"503\n", "RESOURCE_UNAVAILABLE"),
        (b"503\nDNS_NAME_NOT_FOUND\n", "DNS_NAME_NOT_FOUND"),
        (b"503\nprivate_fixture\n", "RESOURCE_UNAVAILABLE"),
        (b"", "RESPONSE_TRUNCATED"),
    ],
)
def test_hls_diagnostics_allow_only_fixed_codes(response: bytes, reason: str) -> None:
    from finintel.recording.bili_trial import _playlist_failure

    async def exercise() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(response)
        reader.feed_eof()
        writer = Mock(spec=asyncio.StreamWriter)
        source = HlsInput(
            BASE,
            "bilibili",
            lambda url: fetch_resource(Path("fixture"), uuid4(), "123", url, "bilibili"),
        )
        with (
            patch("asyncio.open_unix_connection", return_value=(reader, writer)),
            pytest.raises(HlsNetworkFailure, match=f"^{reason}$") as failure,
        ):
            await source.probe()
        assert source.initial is None
        assert _playlist_failure(failure.value) == reason
        assert str(HlsNetworkFailure("private_fixture")) == "NETWORK"

    asyncio.run(exercise())


def short_listing(count: int) -> bytes:
    return (
        b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:1\n"
        + b"".join(f"#EXTINF:1.9999,\n{i}.ts\n".encode() for i in range(1, count + 1))
        + b"#EXT-X-ENDLIST\n"
    )


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize("result", ["rescued", "hung", "legacy"])
def test_stable_short_segment_reopens_same_sequence_within_original_deadline(
    platform: Platform, result: str
) -> None:
    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        seen: list[tuple[int, bool]] = []
        failed = False
        expected = "RESPONSE_TRUNCATED" if result == "legacy" else "HLS_FIRST_BYTE_TIMEOUT"

        async def advance(seconds: float) -> None:
            nonlocal now
            now += seconds

        async def fetch(url: str, *, short: bool = False) -> tuple[str, bytes]:
            nonlocal failed
            if url == BASE:
                assert not short
                return url, short_listing(37)
            number = int(url.rsplit("/", 1)[1].split(".")[0])
            seen.append((number, short))
            if number == 36 and short:
                assert not failed
                await advance(5)
                failed = True
                raise HlsNetworkFailure(expected)
            if number == 36 and result == "hung":
                await advance(7)
                raise TimeoutError
            await advance(2)
            return url, b"G" + bytes([number]) * 187

        source = HlsInput(BASE, platform, fetch, short_fetch=lambda url: fetch(url, short=True))
        source.warn, source.recovered = Mock(), AsyncMock()
        with patch.object(loop, "time", lambda: now), patch("asyncio.sleep", advance):
            await source.probe()
            stream = source.chunks(AsyncMock())
            for number in range(1, 36):
                assert (await anext(stream))[1] == number
            last = now
            if result == "hung":
                with pytest.raises(MediaStalled):
                    await anext(stream)
                assert now - last == 12
                assert source.next_sequence == 36
                source.recovered.assert_not_awaited()
            else:
                assert [part[1] async for part in stream] == [36, 37]
                assert source.next_sequence == 38
                if result == "legacy":
                    assert source.short_fetch is None
                else:
                    source.recovered.assert_awaited_once()
            assert seen[:5] == [(n, False) for n in range(1, 6)]
            assert seen[5:35] == [(n, True) for n in range(6, 36)]
            assert seen[35:37] == [(36, True), (36, False)]
            assert len(seen) == (37 if result == "hung" else 38)
            diagnostics = source.diagnostics()
            assert diagnostics["hls_segment_retries"] == 1
            assert diagnostics["hls_segment_retry_reason"] == expected
            if result != "legacy":
                source.warn.assert_called_once()
            boundary = source.boundary()
            assert boundary is not None
            assert boundary["media_duration_ms"] == (69996 if result == "hung" else 73996)
            assert boundary["endlist_consumed"] is (result != "hung")

    asyncio.run(exercise())


@pytest.mark.parametrize("case", ["batch", "long", "late", "missing", "irregular"])
def test_short_segment_budget_requires_stable_deliveries_duration_and_time(case: str) -> None:
    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        listing = short_listing(6)
        if case == "long":
            listing = listing.replace(b"1.9999,\n6.ts", b"7,\n6.ts")
        count = 0

        async def fetch(url: str) -> tuple[str, bytes]:
            nonlocal now, count
            if url == BASE:
                return url, listing
            count += 1
            if case != "batch":
                now += 7 if case == "irregular" and count == 3 else 2
            return url, b"G" + bytes(187)

        async def guard() -> None:
            nonlocal now
            if case == "late" and count == 5:
                now += 5

        short = AsyncMock()
        source = HlsInput(BASE, "bilibili", fetch, short_fetch=short)
        with patch.object(loop, "time", lambda: now):
            await source.probe()
            if case == "missing":
                assert source.initial
                source.initial = replace(source.initial, durations=())
            assert len([part async for part in source.chunks(guard)]) == 6
            short.assert_not_awaited()
            boundary = source.boundary()
            assert boundary is not None
            assert ("media_duration_ms" in boundary) == (case != "missing")

    asyncio.run(exercise())
