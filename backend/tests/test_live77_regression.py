"""直播时间轴与关场覆盖的脱敏回归。"""

import asyncio
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from finintel.db.models import MediaSegment, RecordingGap
from finintel.summary_phases import EXTRACTED_PREFIX, LIVE_EXCERPT_HEADING
from finintel.timeline import excerpt_repair as repair
from finintel.timeline.audio_gaps import audio_gaps, completion_enabled
from finintel.timeline.coverage import Missing
from finintel.timeline.delta import Entry, Evidence, reduce_delta
from finintel.timeline.transcript_final import ReplayReport, windows
from test_coverage import line, measure


def boundary() -> tuple[RecordingGap, list[MediaSegment]]:
    run = uuid4()
    gap = RecordingGap(
        id=uuid4(),
        session_id=uuid4(),
        start_ms=2700114,
        end_ms=2700122,
        reason="MEDIA_GAP",
        precision="PTS",
    )
    parts = [
        MediaSegment(run_id=run, track="video", sequence_no=i, start_ms=a, end_ms=b)
        for i, a, b in [(44, 2641854, 2700114), (45, 2700122, 2760542)]
    ]
    for i, a, b, count, start, end in [
        (492, 2695822, 2700118, 68731, "242740931/90000", "40521257/15000"),
        (493, 2700118, 2706597, 103654, "243127543/90000", "5415791/2000"),
    ]:
        parts.append(
            MediaSegment(
                run_id=run,
                track="audio",
                sequence_no=i,
                start_ms=a,
                end_ms=b,
                source_pts={
                    "sample_rate": 16000,
                    "sample_count": count,
                    "audio_packet_start": start,
                    "audio_packet_end": end,
                    "speech": {"batch": i, "index": 0},
                },
            )
        )
    return gap, parts


def project(gap: RecordingGap, parts: list[MediaSegment]) -> list[RecordingGap]:
    db = AsyncMock()
    db.scalar.return_value = True
    db.scalars.side_effect = [[gap], [], parts]
    return asyncio.run(audio_gaps(db, gap.session_id))


def test_verified_audio_across_video_gap_reaches_summary_windows() -> None:
    gap, parts = boundary()
    spans = [(p.start_ms, p.end_ms) for p in parts[2:]]
    lines = [line(a, b, corrected=True) for a, b in spans]
    with pytest.raises(ValueError, match="跨越断流"):
        measure(spans, lines, [Missing.model_validate(gap, from_attributes=True)])
    assert project(gap, parts) == []
    assert (gap.start_ms, gap.end_ms) == (2700114, 2700122)
    coverage = measure(spans, lines, [])
    assert windows(coverage) == (tuple(lines),)
    assert coverage.transcribed_ms == 10775


@pytest.mark.parametrize(
    "case",
    [
        "clock",
        "samples",
        "run",
        "order",
        "video",
        "jump",
        "missing",
        "pts",
        "hole",
        "overlap",
        "reason",
        "gap",
        "boundary",
    ],
)
def test_unproven_interval_is_not_hidden(case: str) -> None:
    gap, parts = boundary()
    v, w, a, b = parts
    if case == "clock":
        b.source_pts["audio_packet_start"] = "243127544/90000"
    if case == "samples":
        a.source_pts["sample_count"] += 2
    if case == "run":
        b.run_id = uuid4()
    if case == "order":
        b.sequence_no += 1
    if case == "video":
        w.sequence_no += 1
    if case == "jump":
        b.source_pts["speech"]["packet_jump"] = "1/16"
    if case == "missing":
        del a.source_pts["audio_packet_start"]
    if case == "pts":
        b.source_pts["audio_packet_end"] = "1/0"
    if case == "hole":
        b.start_ms += 1
    if case == "overlap":
        b.start_ms -= 1
    if case == "reason":
        gap.reason = "MEDIA_DISCONTINUITY"
    if case == "gap":
        assert gap.end_ms is not None
        gap.start_ms = v.end_ms = gap.end_ms - 101
    if case == "boundary":
        v.end_ms -= 1
    (projected,) = project(gap, parts)
    if case == "hole":
        # ADR-252 仍将真实的 1ms 音频空洞按相邻片投影，不能消失。
        assert (projected.start_ms, projected.end_ms) == (a.end_ms, b.start_ms)
        assert projected.id == gap.id
    else:
        assert projected is gap


def test_closed_excerpts_preserve_citations_and_edits(monkeypatch: pytest.MonkeyPatch) -> None:
    a = line(0, 1000).model_copy(update={"text": "降息影响债券市场。"})
    b = line(1000, 2000).model_copy(update={"text": "ETF资金流入。"})
    c = line(2000, 3000)
    report = ReplayReport(
        input_hash="fixture",
        prompt_versions={},
        coverage=measure([(0, 3000)], [a, b, c], []),
        timeline=(),
        coverage_notes=(),
        report={},
        limitations=(),
        chapters=(
            {
                "sections": [
                    {"anchor_refs": [str(a.anchor_id)], "heading": "债券市场与降息"},
                    {"anchor_refs": [str(b.anchor_id)], "heading": "增长99%"},
                ]
            },
        ),
    )
    old = tuple(
        Entry(
            uuid4(),
            LIVE_EXCERPT_HEADING if item != c else "原题",
            item.text,
            "closed",
            (item.anchor_id,),
        )
        for item in (a, b, c)
    )
    assert repair.excerpt_title(old[0], report) == "债券市场与降息"
    assert repair.excerpt_title(old[1], report) == EXTRACTED_PREFIX + "ETF、资金流入"
    assert repair.excerpt_title(old[2], report) is None
    head = SimpleNamespace(
        id=uuid4(),
        origin="human",
        schema_version="timeline-live-v1",
        payload={
            "simulated": False,
            "anchor_entity_hashes": {str(v.anchor_id): None for v in (a, b, c)},
        },
    )
    db = AsyncMock()
    db.scalar.return_value = 3
    write = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(repair, "current_timeline", AsyncMock(return_value=head))
    monkeypatch.setattr(repair, "publish", write)
    base = AsyncMock(return_value=old)
    monkeypatch.setattr(repair, "_baseline", base)
    inputs = SimpleNamespace(
        corrected={a.anchor_id: uuid4()},
        entity_hash=None,
        anchor_hashes={a.anchor_id: None, b.anchor_id: None},
    )
    monkeypatch.setattr(repair, "read_inputs", AsyncMock(return_value=inputs))
    assert asyncio.run(repair.update_excerpts(db, report)) is None
    head.origin = "system"
    assert asyncio.run(repair.update_excerpts(db, report)) is None
    write.assert_not_called()
    inputs.corrected = {}
    assert asyncio.run(repair.update_excerpts(db, report)) == write.return_value
    assert write.await_args is not None
    batch = write.await_args.args[1]
    evidence = {x.anchor_id: Evidence(x.raw_version_id, 1, x.start_ms, x.end_ms) for x in (a, b, c)}
    updated, mapping = reduce_delta(old, batch, evidence)
    assert not mapping
    assert updated[2] == old[2]
    assert [(e.key, e.summary, e.state, e.anchors) for e in old] == [
        (e.key, e.summary, e.state, e.anchors) for e in updated
    ]
    base.return_value = tuple(updated)
    assert asyncio.run(repair.update_excerpts(db, report)) is None
    write.assert_awaited_once()


def test_unrelated_run_with_same_video_boundary_cannot_shadow_verified_join() -> None:
    gap, parts = boundary()
    _, other = boundary()
    assert project(gap, parts + other[:2]) == []
    assert project(gap, other[:2] + parts[2:]) == [gap]


def test_release_boundary_excludes_unapproved_history(monkeypatch: pytest.MonkeyPatch) -> None:
    gap, parts = boundary()
    db = AsyncMock()
    db.scalar.return_value = False
    db.scalars.side_effect = [[gap], [], parts]
    assert asyncio.run(audio_gaps(db, gap.session_id)) == [gap]
    approved = uuid4()
    monkeypatch.setattr(
        "finintel.timeline.audio_gaps._REPAIR_SESSION",
        sha256(str(approved).encode("ascii")).hexdigest(),
    )
    assert asyncio.run(completion_enabled(db, approved))
    assert not asyncio.run(completion_enabled(db, gap.session_id))
    db.scalar.return_value = None
    assert not asyncio.run(completion_enabled(db, gap.session_id))
    db.scalar.return_value = True
    assert asyncio.run(completion_enabled(db, gap.session_id))
