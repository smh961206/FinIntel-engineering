"""回归真实录制中的毫秒级视频切片边界与长底噪。"""

from array import array
from uuid import uuid4

import pytest

from finintel.db.models import MediaSegment, RecordingGap
from finintel.recording.speech import speech_edges
from finintel.timeline.audio_gaps import audio_hole_boundary, video_boundary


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


def test_audio_packet_boundaries_are_independent_of_video() -> None:
    from finintel.timeline.audio_gaps import packet_gap

    run = uuid4()
    gap = RecordingGap(
        start_ms=2119775, end_ms=2127372, reason="MEDIA_DISCONTINUITY", precision="PTS"
    )
    left = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=121,
        start_ms=2113240,
        end_ms=2119324,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 97338,
            "audio_packet_end": "190882199/90000",
        },
    )
    right = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=122,
        start_ms=2127321,
        end_ms=2130828,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 56100,
            "audio_packet_end": "191917451/90000",
        },
    )
    assert packet_gap(gap, left, right)
    for obj, key, value in [
        (right, "run_id", uuid4()),
        (gap, "reason", "DISCONNECT"),
        (right, "sequence_no", 123),
        (gap, "start_ms", 2119880),
        (left, "source_pts", {}),
        (right, "source_pts", {**right.source_pts, "audio_packet_end": "2150"}),
    ]:
        old = getattr(obj, key)
        setattr(obj, key, value)
        assert not packet_gap(gap, left, right)
        setattr(obj, key, old)


def test_audio_hole_projects_registered_gap_without_right_packet_clock() -> None:
    from finintel.timeline.audio_gaps import packet_hole

    # 真实卡住场次：登记缺口覆盖到下一片音频起点后 2ms，而右侧包时钟缺失。
    # 相邻音频片的实际空洞是 129112–135559ms，派生范围必须投影到这个空洞。
    run = uuid4()
    gap = RecordingGap(
        start_ms=129159, end_ms=135561, reason="MEDIA_DISCONTINUITY", precision="PTS"
    )
    left = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=23,
        start_ms=123010,
        end_ms=129112,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 97621,
            "audio_packet_end": "156623/1200",
        },
    )
    right = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=24,
        start_ms=135559,
        end_ms=139034,
        source_pts={"sample_rate": 16000, "sample_count": 55600, "audio_packet_end": None},
    )
    assert not packet_hole(gap, left, right)
    assert audio_hole_boundary(gap, left, right)
    projected = RecordingGap(
        id=gap.id,
        session_id=gap.session_id,
        start_ms=left.end_ms,
        end_ms=right.start_ms,
        reason=gap.reason,
        precision=gap.precision,
    )
    assert (projected.start_ms, projected.end_ms) == (129112, 135559)

    for obj, key, value in [
        (gap, "reason", "DISCONNECT"),
        (gap, "precision", "SEGMENT"),
        (gap, "end_ms", None),
        (gap, "start_ms", 127500),
        (gap, "end_ms", 136200),
        (left, "track", "video"),
        (right, "track", "video"),
        (right, "run_id", uuid4()),
        (right, "sequence_no", 26),
        (right, "start_ms", 129112),
    ]:
        old = getattr(obj, key)
        setattr(obj, key, value)
        assert not audio_hole_boundary(gap, left, right)
        setattr(obj, key, old)


def test_verified_audio_join_and_packet_overlap_are_not_transcript_gaps() -> None:
    from finintel.timeline.audio_gaps import audio_join_boundary, packet_gap

    run = uuid4()
    join = RecordingGap(start_ms=420509, end_ms=420520, reason="MEDIA_GAP", precision="PTS")
    sound = MediaSegment(
        track="audio",
        run_id=run,
        start_ms=416795,
        end_ms=420550,
        source_pts={"sample_count": 60080, "sample_rate": 16000},
    )
    assert audio_join_boundary(join, {(420509, 420520)}, sound)
    assert not audio_join_boundary(join, set(), sound)
    gap = RecordingGap(
        start_ms=445060, end_ms=456895, reason="MEDIA_DISCONTINUITY", precision="PTS"
    )
    left = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=97,
        start_ms=439303,
        end_ms=445063,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 92160,
            "audio_packet_end": "1339319/3000",
        },
    )
    right = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=98,
        start_ms=456933,
        end_ms=460688,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 60075,
            "audio_packet_end": "2772389/6000",
        },
    )
    assert packet_gap(gap, left, right)


def test_adjacent_pcm_join_covers_video_gap_between_pieces() -> None:
    from finintel.timeline.audio_gaps import adjacent_pcm_join

    run = uuid4()
    gap = RecordingGap(start_ms=1741378, end_ms=1741383, reason="MEDIA_GAP", precision="PTS")
    left = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=299,
        start_ms=1735228,
        end_ms=1741382,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 98453,
            "audio_packet_end": "78421469/45000",
        },
    )
    right = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=300,
        start_ms=1741382,
        end_ms=1747536,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 98453,
            "audio_packet_end": "157396733/90000",
        },
    )
    assert adjacent_pcm_join(gap, left, right)
    right.source_pts = {**right.source_pts, "audio_packet_end": None}
    assert not adjacent_pcm_join(gap, left, right)
    right.source_pts = {**right.source_pts, "audio_packet_end": "157396733/90000"}
    right.start_ms = 1741383
    assert not adjacent_pcm_join(gap, left, right)


def test_packet_hole_projects_when_video_gap_end_drifts() -> None:
    from finintel.timeline.audio_gaps import packet_gap, packet_hole

    run = uuid4()
    gap = RecordingGap(
        start_ms=4537286, end_ms=4543304, reason="MEDIA_DISCONTINUITY", precision="PTS"
    )
    left = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=801,
        start_ms=4531451,
        end_ms=4537465,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 96224,
            "audio_packet_end": "408461491/90000",
        },
    )
    right = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=802,
        start_ms=4543836,
        end_ms=4545671,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 29350,
            "audio_packet_end": "81839999/18000",
        },
    )
    assert packet_hole(gap, left, right)
    assert not packet_gap(gap, left, right)
    gap.reason = "DISCONNECT"
    assert not packet_hole(gap, left, right)


def test_packet_verified_pcm_covers_video_gap() -> None:
    from finintel.timeline.audio_gaps import pcm_covered_gap

    run = uuid4()
    gap = RecordingGap(start_ms=538782, end_ms=540142, reason="MEDIA_GAP", precision="PTS")
    sound = MediaSegment(
        track="audio",
        run_id=run,
        start_ms=536396,
        end_ms=540151,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 60075,
            "audio_packet_end": "1083101/2000",
        },
    )
    assert pcm_covered_gap(gap, sound)
    sound.source_pts = {**sound.source_pts, "audio_packet_end": None}
    assert not pcm_covered_gap(gap, sound)
    gap.reason = "MEDIA_DISCONTINUITY"
    sound.source_pts = {**sound.source_pts, "audio_packet_end": "1083101/2000"}
    assert not pcm_covered_gap(gap, sound)


def test_short_discontinuity_requires_a_unique_nearby_audio_hole() -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from finintel.timeline.audio_gaps import audio_gaps, packet_hole

    run = uuid4()
    gap = RecordingGap(
        id=uuid4(),
        session_id=uuid4(),
        start_ms=1000,
        end_ms=1600,
        reason="MEDIA_DISCONTINUITY",
        precision="PTS",
    )
    parts = [
        MediaSegment(
            run_id=run,
            sequence_no=i,
            track="audio",
            start_ms=a,
            end_ms=b,
            source_pts={},
        )
        for i, (a, b) in enumerate([(0, 1050), (1250, 1350), (1550, 2200)])
    ]
    left, middle, right = parts
    assert audio_hole_boundary(gap, left, middle)
    assert audio_hole_boundary(gap, middle, right)
    db = AsyncMock()
    db.scalars.side_effect = [[gap], [], parts]
    assert asyncio.run(audio_gaps(db, gap.session_id)) == [gap]
    assert not packet_hole(gap, left, middle)
    middle.run_id = uuid4()
    assert not audio_hole_boundary(gap, left, middle)
    middle.run_id = run
    middle.start_ms = 1100
    assert audio_hole_boundary(gap, left, middle)
    middle.start_ms = 1099
    assert not audio_hole_boundary(gap, left, middle)
    left.end_ms, middle.start_ms = 1450, 1800
    assert not audio_hole_boundary(gap, left, middle)


def test_overlapping_runs_keep_earlier_long_pcm_and_skip_distant_pieces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from finintel.timeline import audio_gaps as module

    session = uuid4()
    covered = RecordingGap(
        id=uuid4(),
        session_id=session,
        start_ms=8100,
        end_ms=8400,
        reason="MEDIA_GAP",
        precision="PTS",
    )
    missing = RecordingGap(
        id=uuid4(),
        session_id=session,
        start_ms=15000,
        end_ms=15100,
        reason="MEDIA_GAP",
        precision="PTS",
    )
    long = MediaSegment(
        track="audio",
        run_id=uuid4(),
        sequence_no=0,
        start_ms=0,
        end_ms=10000,
        source_pts={"sample_rate": 16000, "sample_count": 160000, "audio_packet_end": "10"},
    )
    short = [
        MediaSegment(
            track="audio", run_id=uuid4(), sequence_no=0, start_ms=i, end_ms=i + 1, source_pts={}
        )
        for i in range(1, 5000, 5)
    ]
    original = module.pcm_covered_gap
    examined = []

    def check(gap: RecordingGap, sound: MediaSegment) -> bool:
        examined.append(sound)
        return original(gap, sound)

    monkeypatch.setattr(module, "pcm_covered_gap", check)
    db = AsyncMock()
    db.scalars.side_effect = [[missing, covered], [], [*short, long]]
    assert asyncio.run(module.audio_gaps(db, session)) == [missing]
    assert examined == [long]


def test_adjacent_pcm_join_at_split_batch_start() -> None:
    from finintel.timeline.audio_gaps import adjacent_pcm_join

    run = uuid4()
    gap = RecordingGap(start_ms=7561158, end_ms=7561160, reason="MEDIA_GAP", precision="PTS")
    left = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=1433,
        start_ms=7555123,
        end_ms=7561159,
        source_pts={
            "sample_rate": 16000,
            "sample_count": 96567,
            "audio_packet_end": "42538913/5625",
        },
    )
    pts = {"sample_rate": 16000, "sample_count": 95072, "audio_packet_start": "42538913/5625"}
    right = MediaSegment(
        track="audio",
        run_id=run,
        sequence_no=1434,
        start_ms=7561159,
        end_ms=7567101,
        source_pts=pts,
    )
    assert adjacent_pcm_join(gap, left, right)
    for invalid in (
        {"sample_rate": 8000},
        {"sample_count": 95000},
        {"audio_packet_start": "1/0"},
        {"audio_packet_start": "7563"},
        {"audio_packet_start": "42538914/5625"},
        {"audio_packet_end": "1"},
        {"audio_packet_end": "bad"},
    ):
        right.source_pts = {**pts, **invalid}
        assert not adjacent_pcm_join(gap, left, right)
    right.source_pts = pts
    gap.end_ms = 7561164
    assert not adjacent_pcm_join(gap, left, right)
    gap.end_ms = 7561160
    gap.reason = "MEDIA_DISCONTINUITY"
    assert not adjacent_pcm_join(gap, left, right)
