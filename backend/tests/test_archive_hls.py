from uuid import UUID

from finintel.recording.playback import (
    LivePlayback,
    PlaybackSpan,
    archive_playlist,
    archive_program,
)


def video(identifier: str, start: int, end: int) -> PlaybackSpan:
    return PlaybackSpan(kind="VIDEO", segment_id=UUID(identifier), start_ms=start, end_ms=end)


def gap(start: int, end: int, cause: str = "UNKNOWN") -> PlaybackSpan:
    return PlaybackSpan(
        kind="GAP",
        segment_id=None,
        start_ms=start,
        end_ms=end,
        gap_cause=cause,
        gap_precision="PTS",
    )


def test_archive_program_joins_ms_boundaries_and_stops_at_real_gap() -> None:
    first, second, third = ("00000000-0000-0000-0000-00000000000" + str(i) for i in range(1, 4))
    spans = [
        video(first, 0, 60_000),
        gap(60_000, 60_003),
        video(second, 60_003, 120_003),
        gap(120_003, 125_000, "DISCONNECT"),
        video(third, 125_000, 185_000),
    ]
    index = LivePlayback(session_id=UUID(first), items=spans)
    program = archive_program(index, UUID(second))
    assert program
    assert [part.segment_id for part in program] == [UUID(first), UUID(second)]
    assert archive_program(index, UUID(third))
    assert len(archive_program(index, UUID(third)) or ()) == 1

    playlist = archive_playlist(program).decode()
    assert "#EXT-X-PLAYLIST-TYPE:VOD\n" in playlist
    assert "#EXT-X-TARGETDURATION:60\n" in playlist
    assert playlist.count("#EXT-X-DISCONTINUITY\n") == 1
    assert playlist.count("#EXTINF:60.000,\n") == 2
    assert playlist.endswith("0.ts\n#EXT-X-DISCONTINUITY\n#EXTINF:60.000,\n1.ts\n#EXT-X-ENDLIST\n")
    assert str(first) not in playlist
    assert archive_playlist(program, True).decode() == playlist.replace(
        ".ts", ".ts?audio_only=true"
    )


def test_archive_program_ignores_unavailable_and_non_anchor_request() -> None:
    first = "00000000-0000-0000-0000-000000000011"
    missing = "00000000-0000-0000-0000-000000000012"
    third = "00000000-0000-0000-0000-000000000013"
    index = LivePlayback(
        session_id=UUID(first),
        items=[
            video(first, 0, 60_000),
            PlaybackSpan(kind="UNAVAILABLE", segment_id=None, start_ms=60_000, end_ms=120_000),
            video(third, 120_000, 180_000),
        ],
    )
    assert len(archive_program(index, UUID(first)) or ()) == 1
    assert len(archive_program(index, UUID(third)) or ()) == 1
    assert archive_program(index, UUID(missing)) is None


def test_proven_audio_boundary_is_joined_without_changing_coverage() -> None:
    from finintel.recording.acceptance import metrics

    first, second = str(UUID(int=1)), str(UUID(int=2))
    for width, proof, cause, join in (
        (56, True, "UNKNOWN", True),
        (100, True, "UNKNOWN", True),
        (56, False, "UNKNOWN", False),
        (101, True, "UNKNOWN", False),
        (56, True, "DISCONNECT", False),
        (4, True, "CAPTURE_PAUSE", False),
    ):
        boundary = gap(60000, 60000 + width, cause)
        boundary.audio_continuous = proof
        spans = [video(first, 0, 60000), boundary, video(second, 60000 + width, 120000 + width)]
        index = LivePlayback(session_id=UUID(first), items=spans)
        assert len(archive_program(index, UUID(second)) or ()) == 1 + int(join)
        assert metrics(index)["indexed_video_ms"] == 120000
        assert metrics(index)["join_ms"] == (width if join else 0)
    index = LivePlayback(
        session_id=UUID(first), items=[video(first, 0, 60000), video(second, 60001, 120000)]
    )
    assert len(archive_program(index, UUID(first)) or ()) == 1


def test_boundary_requires_same_verified_run_and_known_ownership() -> None:
    from finintel.db.models import RecordingRun
    from finintel.recording.playback import _audio_boundaries

    a, b = UUID(int=1), UUID(int=2)
    run = RecordingRun(
        id=a,
        process_info={
            "media_gap_validation": "VERIFIED",
            "audio_joins": [[1000, 1056], [2000, 2200], [1, True], "invalid"],
        },
    )
    assert _audio_boundaries([run], {1000: a}, {1056: a}) == {(1000, 1056)}
    assert not _audio_boundaries([run], {1000: a}, {1056: b})
    assert not _audio_boundaries([run], {1000: a}, {})
    run.process_info["media_gap_validation"] = "PENDING"
    assert not _audio_boundaries([run], {1000: a}, {1056: a})


def test_live_continuation_projects_same_reason_as_final_archive() -> None:
    from finintel.db.models import RecordingRun
    from finintel.recording.live_hls import LiveWindow
    from finintel.recording.playback import _live_gap

    prior, current = UUID(int=1), UUID(int=2)
    window = LiveWindow(run_id=current, start_ms=95834, end_ms=102000)
    run = RecordingRun(
        id=current,
        process_info={
            "continued_from": str(prior),
            "previous_end_ms": 95152,
            "start_ms": 95834,
            "gap_reason": "DISCONNECT",
            "gap_precision": "WALL_CLOCK_ESTIMATE",
        },
    )
    bridge = _live_gap(95152, window, [run], prior)
    assert (bridge.gap_cause, bridge.gap_precision) == ("DISCONNECT", "WALL_CLOCK_ESTIMATE")
    assert bridge.end_ms == bridge.start_ms + 682
    assert not bridge.audio_continuous
    assert _live_gap(95151, window, [run], prior).gap_cause == "UNKNOWN"
    assert _live_gap(95152, window, [run], current).gap_cause == "UNKNOWN"
