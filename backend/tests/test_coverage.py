from datetime import UTC, datetime
from uuid import uuid4

import pytest

from finintel.timeline.coverage import Coverage, Line, Missing, Span, summarize


def line(a: int, b: int, *, corrected: bool = False) -> Line:
    return Line(
        anchor_id=uuid4(),
        raw_version_id=uuid4(),
        corrected_version_id=uuid4() if corrected else None,
        start_ms=a,
        end_ms=b,
        precision="SEGMENT",
        raw_text="原稿",
        text="校对" if corrected else "原稿",
    )


def gap(a: int, b: int | None) -> Missing:
    return Missing(start_ms=a, end_ms=b, reason="DISCONNECT", precision="ESTIMATED")


def measure(
    audio: list[Span],
    lines: list[Line],
    gaps: list[Missing],
    extent: int = 0,
    silent: list[Span] | None = None,
) -> Coverage:
    now = datetime.now(UTC)
    return summarize(
        session_id=uuid4(),
        content_id=uuid4(),
        ended_at=now,
        sealed_at=now,
        extent=extent,
        audio=audio,
        lines=lines,
        gaps=gaps,
        silent=silent or [],
    )


def test_overlaps_and_late_arrival() -> None:
    result = measure(
        [(0, 500), (200, 600), (800, 900)],
        [line(800, 900), line(100, 400, corrected=True), line(0, 200)],
        [gap(600, 750), gap(700, 800)],
        1000,
    )
    assert result.partial
    assert (result.audio_ms, result.transcribed_ms, result.corrected_ms) == (700, 500, 300)
    assert (result.audio_bps, result.transcribed_bps, result.corrected_bps) == (7000, 5000, 3000)
    assert [item.start_ms for item in result.lines] == [0, 100, 800]
    assert [(g.start_ms, g.end_ms, g.reason) for g in result.gaps] == [
        (0, 100, "CORRECTION_MISSING"),
        (400, 600, "ASR_MISSING"),
        (600, 750, "DISCONNECT"),
        (700, 800, "DISCONNECT"),
        (800, 900, "CORRECTION_MISSING"),
        (900, 1000, "AUDIO_MISSING"),
    ]


def test_unknown_end() -> None:
    result = measure([(0, 100)], [line(0, 100, corrected=True)], [gap(100, None)])
    assert result.partial
    assert result.duration_ms is None
    assert result.audio_bps is None
    assert result.gaps == (gap(100, None),)
    empty = measure([], [], [])
    assert empty.partial
    assert empty.duration_ms is None


def test_complete_and_floor() -> None:
    result = measure([(0, 1), (1, 3)], [line(0, 1, corrected=True), line(1, 3, corrected=True)], [])
    assert not result.partial
    assert result.corrected_bps == 10000
    assert measure([(0, 1)], [], [], 3).audio_bps == 3333


def test_verified_no_speech_is_not_a_missing_transcript() -> None:
    result = measure(
        [(0, 100), (100, 500)],
        [line(0, 100, corrected=True)],
        [],
        silent=[(100, 500)],
    )

    assert not result.partial
    assert result.gaps == ()
    assert (result.transcribed_ms, result.no_speech_ms, result.corrected_ms) == (100, 400, 100)


def test_no_speech_needs_disjoint_registered_audio() -> None:
    with pytest.raises(ValueError, match="无语音证据超出"):
        measure([(0, 300)], [line(0, 300, corrected=True)], [], silent=[(250, 350)])
    with pytest.raises(ValueError, match="无语音证据与逐字稿重叠"):
        measure([(0, 300)], [line(0, 300, corrected=True)], [], silent=[(100, 200)])


def test_reject_contradictory_evidence() -> None:
    with pytest.raises(ValueError, match="断流"):
        measure([(0, 300)], [line(0, 300)], [gap(100, 200)])
    with pytest.raises(ValueError, match="开放"):
        measure([(0, 100)], [], [gap(50, None)])
    with pytest.raises(ValueError, match="区间"):
        measure([(1, 1)], [], [])


@pytest.mark.parametrize("reason", ["MEDIA_DISCONTINUITY", "MEDIA_GAP"])
def test_short_gap_projects_before_freezing_transcript(reason: str) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from finintel.db.models import MediaSegment, RecordingGap
    from finintel.timeline.audio_gaps import audio_gaps
    from finintel.timeline.transcript_final import windows

    session, run = uuid4(), uuid4()
    source = RecordingGap(
        id=uuid4(),
        session_id=session,
        start_ms=1064753,
        end_ms=1065622,
        reason=reason,
        precision="PTS",
    )
    audio = [(1061057, 1064331), (1065561, 1069973)]
    pieces = [
        MediaSegment(
            track="audio",
            run_id=run,
            sequence_no=i,
            start_ms=a,
            end_ms=b,
            source_pts={"sample_rate": 16000, "sample_count": (b - a) * 16},
        )
        for i, (a, b) in enumerate(audio, 191)
    ]
    db = AsyncMock()
    db.scalars.side_effect = [[source], [], pieces]
    lines = [line(*audio[1], corrected=True)]
    with pytest.raises(ValueError, match="跨越断流"):
        measure(audio, lines, [gap(source.start_ms, source.end_ms)], silent=[audio[0]])

    (projected,) = asyncio.run(audio_gaps(db, session))
    assert (projected.start_ms, projected.end_ms) == (1064331, 1065561)
    assert (source.start_ms, source.end_ms) == (1064753, 1065622)
    assert (projected.id, projected.reason, projected.precision) == (source.id, reason, "PTS")
    missing = Missing.model_validate(projected, from_attributes=True)
    frozen = measure(audio, lines, [missing], silent=[audio[0]])
    assert frozen.partial
    assert missing in frozen.gaps
    assert windows(frozen) == (tuple(lines),)
    with pytest.raises(ValueError, match="跨越断流"):
        measure(audio, [line(1064300, 1065600)], [missing])
