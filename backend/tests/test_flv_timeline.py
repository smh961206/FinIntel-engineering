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


def long_group(rewind: int = 1099) -> list[bytes]:
    # 18:00 场：视频 83022 → 81923，音频 83060 → 81950，前 39 个标签相同。
    video = [
        label(
            9,
            81923 + round(rewind * i / 20),
            (b"\x17" if not i else b"\x27") + b"\x01\0\0\0frame" + bytes([i]),
        )
        for i in range(21)
    ]
    audio = [
        label(8, 81950 + round((rewind + 11) * i / 26), b"\xaf\x01sound" + bytes([i]))
        for i in range(27)
    ]
    return sorted(video + audio, key=timestamp)


@pytest.mark.parametrize("chunk_size", [1, 13, 511, 131072])
@pytest.mark.parametrize("diverges", [True, False])
def test_extended_dual_track_rewind_preserves_every_packet(chunk_size: int, diverges: bool) -> None:
    group = long_group()
    again = group.copy()
    if diverges:
        original = group[39]
        again[39] = label(original[0], timestamp(original), original[11:-4] + b"-new")
    gap = label(9, 85500, b"\x17\x01\0\0\0after-gap")
    tags = [*group, label(18, 0, b"meta"), *again, gap]
    raw = HEADER + b"".join(tags)
    timeline = FlvTimeline(repair=True)
    observed = FlvTimeline(repair=False)
    assert observed.feed(raw) == b""
    output = (
        b"".join(timeline.feed(raw[i : i + chunk_size]) for i in range(0, len(raw), chunk_size))
        + timeline.finish()
    )
    assert_payloads(output, tags)
    assert observed.media_tags == timeline.media_tags == 97
    assert timeline.duplicate_tags == 0
    assert timeline.rebased_epochs == 1
    assert timeline.epoch_offset == 83060 + 1 - 81923
    offset = len(HEADER)
    last = {8: -1, 9: -1}
    for i, item in enumerate(tags):
        actual = output[offset : offset + len(item)]
        offset += len(item)
        if item[0] in last:
            assert timestamp(actual) > last[item[0]]
            last[item[0]] = timestamp(actual)
            shift = timeline.epoch_offset if i > len(group) else 0
            assert timestamp(actual) == timestamp(item) + shift


@pytest.mark.parametrize(
    "case", ["no_script", "config", "audio_differs", "single_track", "ambiguous", "too_long"]
)
def test_extended_rewind_requires_a_unique_dual_track_anchor(case: str) -> None:
    group = long_group(2001 if case == "too_long" else 1099)
    if case == "single_track":
        group = [t for t in group if t[0] == 9]
    if case == "ambiguous":
        group.insert(0, group[0])
    again = group.copy()
    if case == "audio_differs":
        again[1] = label(8, 81950, b"\xaf\x01changed")
    marker = [] if case == "no_script" else [label(18, 0, b"meta")]
    if case == "config":
        marker.append(label(9, 0, b"\x17\x00config"))
    timeline = FlvTimeline(repair=True)
    with pytest.raises(FlvContinuityError, match="修整超限"):
        timeline.feed(HEADER + b"".join(group + marker + again))
    assert timeline.duplicate_tags == 0
    assert timeline.rebased_epochs == 0


def long_tail() -> list[bytes]:
    # 19:41 场首次重传前的双轨顺序与跨度。
    start = 921400705
    group = sorted(
        [
            *(
                label(
                    9,
                    start + round(3818 * i / 84),
                    (b"\x17" if not i else b"\x27") + b"\x01\0\0\0" + bytes([i]),
                )
                for i in range(85)
            ),
            *(
                label(8, start + 12 + round(3831 * i / 165), b"\xaf\x01" + bytes([i]))
                for i in range(166)
            ),
        ],
        key=timestamp,
    )
    return group


@pytest.mark.parametrize("chunk", [1, 17, 65536])
def test_long_exact_replays_preserve_new_packets_and_all_original_audio(chunk: int) -> None:
    first = long_tail()
    start = timestamp(first[0])
    more = [
        label(kind, start + stamp, (b"\x27\x01\0\0\0" if kind == 9 else b"\xaf\x01") + b"new")
        for kind, stamp in ((9, 3863), (8, 3867), (8, 3890), (9, 3908), (8, 3913), (8, 3936))
    ]
    marker = label(18, 0, b"metadata")
    source = HEADER + b"".join([*first, marker, *first, *more, marker, *first, *more[:-2]])
    raw = FlvTimeline(repair=False)
    raw.feed(source)
    assert raw.media_tags == 763
    assert raw.elapsed_ms == 3936
    derived = FlvTimeline(repair=True)
    output = b"".join(derived.feed(source[i : i + chunk]) for i in range(0, len(source), chunk))
    assert output + derived.finish() == HEADER + b"".join([*first, marker, *more, marker])
    assert derived.media_tags == 257
    assert derived.duplicate_tags == 506
    assert derived.duplicate_groups == 2
    assert derived.rebased_epochs == 0
    assert not derived.finish()


@pytest.mark.parametrize(
    "case",
    [
        "video",
        "audio",
        "prefix",
        "truncated",
        "ambiguous",
        "limit",
        "bytes",
        "time",
        "config",
        "unmarked",
    ],
)
def test_long_tail_replay_keeps_raw_evidence_and_rejects_unproven_continuation(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = long_tail()
    start = timestamp(group[0])
    marker = label(18, 0, b"metadata")
    next_frame = label(9, start + 3863, b"\x27\x01\0\0\0after")
    source = HEADER + b"".join([*group, marker, *group, next_frame])
    raw = FlvTimeline(repair=False)
    raw.feed(source)
    assert raw.media_tags == 503
    assert raw.elapsed_ms == 3863
    again = group.copy()
    if case in ("video", "audio"):
        track = 9 if case == "video" else 8
        i = max(i for i, tag in enumerate(group) if tag[0] == track)
        again[i] = label(track, timestamp(group[i]), group[i][11:-4] + b"changed")
    elif case == "prefix":
        again = again[:-5]
    elif case == "truncated":
        again = [*again[:-2], again[-2][:8]]
    elif case == "ambiguous":
        group.insert(0, group[0])
    elif case == "limit":
        monkeypatch.setattr(flv_timeline, "MAX_LONG_REPLAY_TAGS", 250)
    elif case == "time":
        monkeypatch.setattr(flv_timeline, "MAX_LONG_REPLAY_MS", 3817)
    elif case == "bytes":
        monkeypatch.setattr(flv_timeline, "MAX_REPLAY_BYTES", sum(map(len, group)) - 1)
    elif case == "config":
        marker += label(8, 0, b"\xaf\x00config")
    else:
        marker = b""
    derived = FlvTimeline(repair=True)
    data = HEADER + b"".join([*group, marker, *again])
    if case in {"prefix", "truncated"}:
        derived.feed(data)
        with pytest.raises(FlvContinuityError, match="修整超限"):
            derived.finish()
    else:
        with pytest.raises(FlvContinuityError, match="修整超限"):
            derived.feed(data)
    assert derived.last_dts == start + 3818
    assert derived.duplicate_tags == derived.rebased_epochs == 0


def test_repeated_tail_does_not_prove_the_first_video_rewind() -> None:
    # 11:08 场。脚本头后音频与此前相同，视频负载不同，第二组又重复第一组。
    # 后两组相同不能反证首次回拨安全，也不能以音频摘要删除新画面。
    first = long_group(1539)
    changed = [label(9, timestamp(t), t[11:-4] + b"-changed") if t[0] == 9 else t for t in first]
    suffix = [label(18, 0, b"metadata"), *changed]
    source = HEADER + b"".join(first + suffix + suffix)
    original = FlvTimeline(repair=False)
    assert original.feed(source) == b""
    assert not original.buffer
    assert original.media_tags == 3 * len(first)
    derived = FlvTimeline(repair=True)
    with pytest.raises(FlvContinuityError, match="修整超限"):
        derived.feed(source)
    assert derived.rebased_epochs == derived.duplicate_tags == 0


def test_exactly_forty_ms_rewind_needs_one_extra_tick_for_strict_dts() -> None:
    tags = [
        label(9, 1500, b"\x17\x01\0\0\0first"),
        label(18, 0, b"meta"),
        label(9, 1460, b"\x17\x01\0\0\0new"),
    ]
    timeline = FlvTimeline(repair=True)
    output = timeline.feed(HEADER + b"".join(tags))
    assert_payloads(output, tags)
    assert timeline.last_dts == 1501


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


def eof_group() -> list[bytes]:
    # 12 月 29 日样本末组。只复用两轨包数与边界，以合成负载验证按字节比较。
    return sorted(
        [
            *(
                label(
                    9,
                    round(2681 * i / 59),
                    (b"\x17" if not i else b"\x27") + b"\x01\0\0\0" + bytes([i]),
                )
                for i in range(60)
            ),
            *(label(8, 17 + round(2694 * i / 116), b"\xaf\x01" + bytes([i])) for i in range(117)),
        ],
        key=timestamp,
    )


@pytest.mark.parametrize("chunk", [1, 37, 65536])
@pytest.mark.parametrize("span", [(45, 46), (100, 100), (50, 0)])
def test_eof_keeps_original_last_inter_frame_and_all_audio(
    chunk: int, span: tuple[int, int]
) -> None:
    repeated = eof_group()
    tail = [label(9, 2681 + span[0], b"\x27\x01\0\0\0final")]
    if span[1]:
        tail += [label(8, 2734, b"\xaf\x01a"), label(8, 2711 + span[1], b"\xaf\x01b")]
        if span[1] == 100:
            tail.append(label(8, 2770, b"\xaf\x01c"))
    original = HEADER + b"".join(
        repeated + sorted(tail, key=timestamp) + [label(18, 0, b"metadata")]
    )
    source = original + b"".join(repeated)
    timeline = FlvTimeline(repair=True)
    output = b"".join(timeline.feed(source[i : i + chunk]) for i in range(0, len(source), chunk))
    assert output == original
    assert timeline.duplicate_groups == 0
    assert timeline.finish() == b""
    assert timeline.finish() == b""
    assert (timeline.duplicate_groups, timeline.duplicate_tags) == (1, 177)
    assert timeline.media_tags == len(repeated) + len(tail)
    assert timeline.rebased_epochs == timeline.adjusted == 0
    raw = FlvTimeline(repair=False)
    raw.feed(source)
    assert raw.media_tags == 2 * len(repeated) + len(tail)


@pytest.mark.parametrize(
    "case", ["key", "two", "video_limit", "audio_limit", "changed", "partial", "continuation"]
)
def test_eof_rejects_unproven_inter_frame_tail(case: str) -> None:
    repeated = eof_group()
    frame = b"\x17" if case == "key" else b"\x27"
    tail = [
        label(9, 2782 if case == "video_limit" else 2726, frame + b"\x01\0\0\0final"),
        label(8, 2734, b"\xaf\x01a"),
        label(8, 2757, b"\xaf\x01b"),
    ]
    if case == "two":
        tail.append(label(9, 2771, b"\x27\x01\0\0\0second"))
    if case == "audio_limit":
        tail.append(label(8, 2812, b"\xaf\x01c"))
    original = HEADER + b"".join(
        repeated + sorted(tail, key=timestamp) + [label(18, 0, b"metadata")]
    )
    if case == "changed":
        repeated[-1] = label(8, 2711, b"\xaf\x01changed")
    extra = {"partial": tail[0][:9], "continuation": label(8, 2734, b"\xaf\x01later")}.get(
        case, b""
    )
    timeline = FlvTimeline(repair=True)
    data = original + b"".join(repeated) + extra
    if case in {"continuation", "changed"}:
        with pytest.raises(FlvContinuityError, match="修整超限"):
            timeline.feed(data)
    else:
        timeline.feed(data)
        with pytest.raises(FlvContinuityError, match="修整超限"):
            timeline.finish()
    assert timeline.duplicate_groups == 0
