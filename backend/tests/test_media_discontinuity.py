import subprocess
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from finintel.recording.lease import Video
from finintel.recording.media_discontinuity import MEDIA_DISCONTINUITY, scan_media_gaps
from finintel.recording.session import Gap


def test_only_dual_track_uncovered_interval_is_reported(tmp_path: Path) -> None:
    def ranges(*values: tuple[int, int]) -> list[tuple[Decimal, Decimal]]:
        return [(Decimal(start), Decimal(end)) for start, end in values]

    video = Video("video-000000.mkv", "digest", 1, 1000, 5000)
    tracks = {
        "video": ranges((0, 100), (100, 200), (900, 1000), (3000, 3100)),
        "audio": ranges((0, 100), (100, 950), (950, 1050), (3100, 3200)),
    }
    with patch("finintel.recording.media_discontinuity._packet_ranges", return_value=tracks):
        # The short video-only jump has continuous audio; the second jump is a real dual gap.
        assert scan_media_gaps(tmp_path, [video], 1000) == (
            Gap(2050, 4000, MEDIA_DISCONTINUITY, "PTS"),
        )


def test_real_mkv_with_internal_packet_timestamp_jump(tmp_path: Path) -> None:
    path = tmp_path / "video-000000.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x72:rate=20:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-vf",
            "setpts=PTS+if(gte(T\\,1)\\,2/TB\\,0)",
            "-af",
            "asetpts=PTS+if(gte(T\\,1)\\,2/TB\\,0)",
            "-fps_mode",
            "passthrough",
            "-c:v",
            "libx264",
            "-bf",
            "0",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        timeout=15,
    )
    gaps = scan_media_gaps(tmp_path, [Video(path.name, "digest", path.stat().st_size, 0, 4100)], 0)
    assert len(gaps) == 1
    assert 950 <= gaps[0].start_ms <= 1100
    assert 2900 <= gaps[0].end_ms <= 3100


def test_only_continuous_audio_can_bridge_a_short_video_boundary(tmp_path: Path) -> None:
    from finintel.recording.media_discontinuity import media_gap_evidence

    def tracks(audio: tuple[int, ...]) -> dict[str, list[tuple[Decimal, Decimal]]]:
        return {
            "audio": [(Decimal(v), Decimal(v + 42)) for v in audio],
            "video": [(Decimal(audio[0]), Decimal(audio[-1] + 42))],
        }

    # 16:59 抖音场第 4、5 片边界。容器把 42.67ms 的包时长写为 42ms。
    left = Video("a.mkv", "a", 1, 95834, 336018)
    right = Video("b.mkv", "b", 1, 336074, 396074)
    before = tracks((239988, 240031, 240073, 240116, 240159, 240201))
    after = tracks((240244, 240287, 240329, 240372))
    for prior, later, width, expected in (
        (before, after, 56, True),
        (before, tracks((240287, 240329, 240372)), 56, False),
        (tracks((239988, 240031, 240073, 240159, 240201)), after, 56, False),
        (before, after, 101, False),
        (tracks((200000, 200042)), tracks((200084, 200126)), 56, False),
    ):
        manifest: dict[str, object] = {}
        adjusted = Video(right.name, right.digest, right.size, left.end_ms + width, right.end_ms)
        with patch(
            "finintel.recording.media_discontinuity._packet_ranges", side_effect=[prior, later]
        ):
            media_gap_evidence(tmp_path, [left, adjusted], left.start_ms, manifest)
        assert manifest["media_gap_validation"] == "VERIFIED"
        assert manifest.get("audio_joins", []) == ([[336018, 336074]] if expected else [])
