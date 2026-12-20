"""HLS 备用输入的安全、候选与有序媒体读取离线验证。"""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

import h11
import pytest

from finintel.auth.hls_media import fetch_hls, hls_host, hls_reference
from finintel.recording.hls_input import HlsInput, MediaPlaylist, parse_playlist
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
        with patch("asyncio.open_connection") as connect:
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
        stream.initial = replace(stream.initial, target=0.01)
        chunks = stream.chunks(AsyncMock())
        assert await anext(chunks) == first
        with pytest.raises(MediaStalled, match="HLS_MEDIA_STALLED"):
            await anext(chunks)
        assert stream.next_sequence == 11

    with patch("finintel.recording.hls_input.MEDIA_IDLE_SECONDS", 0.03):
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

    asyncio.run(exercise())
