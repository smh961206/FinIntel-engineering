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
        gap_cause=cause,  # type: ignore[arg-type]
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
