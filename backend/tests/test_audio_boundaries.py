"""回归真实录制中的毫秒级视频切片边界与长底噪。"""

from array import array
from uuid import uuid4

import pytest

from finintel.db.models import MediaSegment, RecordingGap
from finintel.recording.speech import speech_edges
from finintel.timeline.audio_gaps import video_boundary


@pytest.mark.parametrize("width", [2, 3, 5, 6])
def test_only_continuous_pcm_may_bridge_video_pts(width: int) -> None:
    run = uuid4()
    gap = RecordingGap(start_ms=300, end_ms=300 + width, precision="PTS", reason="MEDIA_GAP")
    left = MediaSegment(track="video", run_id=run, sequence_no=1, end_ms=300)
    right = MediaSegment(track="video", run_id=run, sequence_no=2, start_ms=300 + width)
    audio = MediaSegment(
        track="audio",
        run_id=run,
        start_ms=280,
        end_ms=310,
        source_pts={"sample_count": 480, "sample_rate": 16000},
    )
    assert video_boundary(gap, left, right, audio) == (width <= 5)
    for obj, key, value in [
        (gap, "reason", "DISCONNECT"),
        (gap, "precision", "UNKNOWN"),
        (gap, "end_ms", None),
        (right, "run_id", uuid4()),
        (right, "sequence_no", 4),
        (audio, "source_pts", {}),
        (audio, "start_ms", 301),
        (audio, "source_pts", {"sample_count": 80, "sample_rate": 16000}),
    ]:
        old = getattr(obj, key)
        setattr(obj, key, value)
        assert not video_boundary(gap, left, right, audio)
        setattr(obj, key, old)


def test_long_background_with_short_utterance() -> None:
    levels = [300] * 1350
    levels[30] = 9000
    levels[290:296] = [800] * 6
    levels[1138:1198] = [4000] * 60
    pcm = array("h", (v for level in levels for v in (level, -level) * 160))
    assert speech_edges(pcm.tobytes()) == [22760]
