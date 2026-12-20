"""源媒体回放时间戳可以安全续接，原始编码负载和原始观测保持可核验。"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.recording import flv_timeline
from finintel.recording.continuous_processor import Processor
from finintel.recording.flv_continuity import FlvContinuityError, timestamp, with_timestamp
from finintel.recording.flv_timeline import FlvTimeline

HEADER = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"


def label(kind: int, stamp: int, body: bytes) -> bytes:
    header = bytes([kind]) + len(body).to_bytes(3, "big") + bytes(7)
    return with_timestamp(header + body + (len(body) + 11).to_bytes(4, "big"), stamp)


def test_metadata_keyframe_rewind_rebases_both_tracks_and_preserves_payload() -> None:
    tags = [
        label(9, 1000, b"\x17\x01\x00\x00\x00first"),
        label(9, 1500, b"\x27\x01\x00\x00\x00last"),
        label(8, 1542, b"\xaf\x01audio"),
        label(18, 0, b"metadata"),
        label(9, 1006, b"\x17\x01\x00\x00\x00replay"),
        label(8, 1040, b"\xaf\x01replay-audio"),
        label(9, 1060, b"\x27\x01\x00\x00\x00next"),
    ]
    source = HEADER + b"".join(tags)
    observed = FlvTimeline(repair=False)
    observed.feed(source)
    assert observed.elapsed_ms == 542
    repaired = FlvTimeline(repair=True)
    output = b"".join(repaired.feed(source[i : i + 7]) for i in range(0, len(source), 7))
    assert len(output) == len(source)
    assert repaired.rebased_epochs == 1
    assert repaired.adjusted == 3
    offset = len(HEADER)
    for original, expected in zip(tags, (1000, 1500, 1542, 0, 1543, 1577, 1597), strict=True):
        result = output[offset : offset + len(original)]
        assert timestamp(result) == expected
        assert result[11:] == original[11:]
        offset += len(original)
    assert not repaired.buffer


def test_unmarked_or_large_rewind_does_not_guess_source_timeline() -> None:
    for separator, rewind in ((b"", 1006), (label(18, 0, b"meta"), 1)):
        normalizer = FlvTimeline(repair=True)
        with pytest.raises(FlvContinuityError, match="修整超限"):
            normalizer.feed(
                HEADER
                + label(9, 1500, b"\x17\x01\x00\x00\x00first")
                + separator
                + label(9, rewind, b"\x17\x01\x00\x00\x00rewind")
            )


def dual_track() -> list[bytes]:
    return [
        label(9, 1000, b"\x17\x01\x00\x00\x00key"),
        label(8, 1005, b"\xaf\x01audio-1"),
        label(9, 1055, b"\x27\x01\x00\x00\x00next"),
        label(8, 1060, b"\xaf\x01audio-2"),
    ]


def assert_payloads(output: bytes, tags: list[bytes]) -> None:
    offset = len(HEADER)
    for tag in tags:
        actual = output[offset : offset + len(tag)]
        assert actual[:4] == tag[:4]
        assert actual[8:] == tag[8:]
        offset += len(tag)
    assert offset == len(output)


@pytest.mark.parametrize("chunk_size", [1, 11, 127, 65536])
def test_replayed_media_is_removed_only_from_derivative(chunk_size: int) -> None:
    group = dual_track()
    # 真实故障形态：首次回拨音频相同、视频不同。其后同一组双轨又重播两次。
    previous = [label(9, 1000, b"\x17\x01\x00\x00\x00different"), *group[1:]]
    metadata = [label(18, 0, bytes([i])) for i in range(3)]
    new = [label(9, 1110, b"\x27\x01\x00\x00\x00unique"), label(8, 1112, b"\xaf\x01new")]
    tags = previous + [tag for meta in metadata for tag in (meta, *group)] + new
    source = HEADER + b"".join(tags)
    journal = FlvTimeline(repair=False)
    derived = FlvTimeline(repair=True)
    result = bytearray()
    for i in range(0, len(source), chunk_size):
        piece = source[i : i + chunk_size]
        assert journal.feed(piece) == b""
        result.extend(derived.feed(piece))
    assert derived.finish() == b""
    assert journal.media_tags == 18
    assert journal.duplicate_tags == 0
    assert journal.elapsed_ms == 112
    assert derived.media_tags == 10
    assert derived.rebased_epochs == 1
    assert derived.duplicate_groups == 2
    assert derived.duplicate_tags == 8
    assert_payloads(bytes(result), [*previous, metadata[0], *group, *metadata[1:], *new])


@pytest.mark.parametrize("partial", [1, 2, 3])
def test_unfinished_match_at_eof_preserves_every_complete_packet(partial: int) -> None:
    group = dual_track()
    tags = [*group, label(18, 0, b"metadata"), *group[:partial]]
    timeline = FlvTimeline(repair=True)
    output = timeline.feed(HEADER + b"".join(tags) + group[partial][:12])
    tail = timeline.finish()
    assert len(tail) == sum(map(len, group[:partial]))
    assert_payloads(output + tail, tags)
    assert timeline.duplicate_tags == 0
    assert timeline.finish() == b""


@pytest.mark.parametrize(
    "case",
    [
        "audio",
        "video",
        "dts",
        "cts",
        "single_track",
        "one_audio",
        "config",
        "ambiguous",
        "no_overlap",
        "tag_limit",
        "byte_limit",
    ],
)
def test_ambiguous_or_changed_replay_preserves_both_tracks(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, again = dual_track(), dual_track()
    marker = [label(18, 0, b"metadata")]
    if case == "audio":
        again[-1] = label(8, 1060, b"\xaf\x01changed")
    elif case == "video":
        again[2] = label(9, 1055, b"\x27\x01\x00\x00\x00changed")
    elif case == "dts":
        again[-1] = with_timestamp(again[-1], 1061)
    elif case == "cts":
        again[2] = label(9, 1055, b"\x27\x01\x00\x00\x01next")
    elif case == "single_track":
        first, again = first[::2], again[::2]
    elif case == "one_audio":
        first, again = first[:-1], again[:-1]
    elif case == "config":
        marker.append(label(8, 0, b"\xaf\x00config"))
    elif case == "ambiguous":
        first.insert(0, first[0])
    elif case == "no_overlap":
        first[1] = again[1] = with_timestamp(first[1], 1056)
    elif case == "tag_limit":
        monkeypatch.setattr(flv_timeline, "MAX_REPLAY_TAGS", 3)
    elif case == "byte_limit":
        monkeypatch.setattr(flv_timeline, "MAX_REPLAY_BYTES", sum(map(len, first)) - 1)
    tags = first + marker + again
    timeline = FlvTimeline(repair=True)
    output = timeline.feed(HEADER + b"".join(tags)) + timeline.finish()
    assert_payloads(output, tags)
    assert timeline.duplicate_tags == 0
    assert timeline.rebased_epochs == 1


def test_online_feeder_flushes_partial_match_before_closing(tmp_path: Path) -> None:
    async def check() -> None:
        group = dual_track()
        tags = [*group, label(18, 0, b"meta"), *group[:2]]
        journal = Mock(media_format="flv")
        source = AsyncMock()
        source.__aiter__.return_value = [HEADER + b"".join(tags)]
        journal.chunks.return_value = source
        child = Mock(spec=asyncio.subprocess.Process)
        child.stdin = Mock(spec=asyncio.StreamWriter)
        child.stderr = AsyncMock(spec=asyncio.StreamReader)
        child.stderr.read.return_value = b""
        with patch("asyncio.create_subprocess_exec", return_value=child):
            processor = await Processor.start(tmp_path, (1, 2), journal)
            assert await processor.feeder
            await processor.diagnostics
        child.stdin.close.assert_called_once()
        assert_payloads(b"".join(call.args[0] for call in child.stdin.write.call_args_list), tags)

    asyncio.run(check())
