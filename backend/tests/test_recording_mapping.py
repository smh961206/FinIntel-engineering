"""跨片区间以封存边界为准。"""

from uuid import uuid4

import pytest

from finintel.db.models import MediaSegment
from finintel.recording.mapping import _cover

ORIGIN = 1907


def _audio() -> MediaSegment:
    return MediaSegment(
        id=uuid4(),
        artifact_id=uuid4(),
        track="audio",
        run_id=uuid4(),
        sequence_no=2,
        start_ms=5500,
        end_ms=8001,
        precision="SEGMENT",
        source_pts={"sample_count": 40001, "sample_rate": 16000},
    )


def _video(audio: MediaSegment, seq: int, left: int, right: int) -> MediaSegment:
    return MediaSegment(
        id=uuid4(),
        artifact_id=uuid4(),
        track="video",
        run_id=audio.run_id,
        sequence_no=seq,
        start_ms=left,
        end_ms=right,
        precision="PTS",
        source_pts={
            "source": "ffmpeg_segment_csv",
            "run_start_ms": left - ORIGIN,
            "run_end_ms": right - ORIGIN,
        },
    )


def test_nonuniform_video_intersections() -> None:
    audio = _audio()
    clips = [
        _video(audio, 0, ORIGIN, 5802),
        _video(audio, 1, 5802, 6200),
        _video(audio, 2, 6200, 8070),
    ]
    result = _cover(audio, ORIGIN, clips)
    assert result.status == "MAPPED"
    assert [s.segment_id for s in result.items] == [v.id for v in clips]
    assert [(s.start_ms, s.end_ms, s.offset_ms) for s in result.items] == [
        (5500, 5802, 3593),
        (5802, 6200, 0),
        (6200, 8001, 0),
    ]


@pytest.mark.parametrize(
    ("start", "seq", "status"),
    [
        (6001, 1, "INCOMPLETE"),
        (5999, 1, "INVALID"),
        (6000, 2, "INCOMPLETE"),
    ],
)
def test_discontinuity_discards_prefix(start: int, seq: int, status: str) -> None:
    audio = _audio()
    result = _cover(
        audio, ORIGIN, [_video(audio, 0, ORIGIN, 6000), _video(audio, seq, start, 9000)]
    )
    assert result.status == status
    assert not result.items


def test_missing_tail_not_rounded_down() -> None:
    audio = _audio()
    assert _cover(audio, ORIGIN, [_video(audio, 0, ORIGIN, 8000)]).status == "INCOMPLETE"


def test_reject_foreign_run_and_unverified_timestamps() -> None:
    audio = _audio()
    clip = _video(audio, 0, ORIGIN, 8001)
    assert _cover(audio, ORIGIN, [clip]).status == "MAPPED"
    assert _cover(_audio(), ORIGIN, [clip]).status == "INVALID"
    assert _cover(audio, ORIGIN - 1, [clip]).status == "INVALID"
    audio.source_pts["sample_count"] = 40000
    assert _cover(audio, ORIGIN, [clip]).status == "INVALID"


def test_reject_boolean_as_zero() -> None:
    audio = _audio()
    clip = _video(audio, 0, ORIGIN, 8001)
    clip.source_pts["run_start_ms"] = False
    assert _cover(audio, ORIGIN, [clip]).status == "INVALID"
