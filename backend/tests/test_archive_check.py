"""单场封存验收不能把空档、缺片或重复事件算作通过。"""

from uuid import uuid4

import pytest

from finintel.recording.archive_check import check_timeline
from finintel.recording.playback import LivePlayback, PlaybackSpan
from finintel.runtime.models import LivePayload


def timeline() -> tuple[LivePlayback, LivePayload]:
    sid = uuid4()
    index = LivePlayback(
        session_id=sid,
        items=[
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=0, end_ms=20066),
            PlaybackSpan(
                kind="GAP",
                segment_id=None,
                start_ms=20066,
                end_ms=60000,
                gap_cause="CAPTURE_PAUSE",
                gap_precision="WALL_CLOCK_ESTIMATE",
            ),
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=60000, end_ms=120000),
        ],
    )
    return index, LivePayload(
        session_id=sid, recording_state="STOPPED", session_state="CLOSED", recorded_ms=80066
    )


def test_duration_excludes_pause() -> None:
    index, event = timeline()
    assert check_timeline(index, [event]) == 80066
    for events in ([], [event, event], [event.model_copy(update={"recorded_ms": 120000})]):
        with pytest.raises(ValueError, match="下播事件"):
            check_timeline(index, events)


@pytest.mark.parametrize("fault", ["hole", "overlap", "missing", "open"])
def test_incomplete_playback(fault: str) -> None:
    index, event = timeline()
    if fault == "missing":
        index.items[0].kind = "UNAVAILABLE"
    elif fault == "open":
        index.items[-1].end_ms = None
    else:
        index.items[1].end_ms = 60001 if fault == "overlap" else 59999
    with pytest.raises(ValueError, match="时间轴"):
        check_timeline(index, [event])
