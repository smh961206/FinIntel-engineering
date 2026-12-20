"""同进程 FLV 上游换线的时间轴与编解码配置门禁。"""

import subprocess
from pathlib import Path

import pytest

from finintel.recording.flv_continuity import (
    FlvConfigurationChanged,
    FlvContinuity,
    FlvContinuityError,
    media_track,
    timestamp,
)


def tag(kind: int, at: int, payload: bytes) -> bytes:
    size = len(payload)
    return (
        bytes([kind])
        + size.to_bytes(3, "big")
        + (at & 0xFFFFFF).to_bytes(3, "big")
        + bytes([(at >> 24) & 0xFF])
        + bytes(3)
        + payload
        + (size + 11).to_bytes(4, "big")
    )


def test_reconnect_drops_duplicate_headers_and_preserves_wall_gap() -> None:
    continuity = FlvContinuity()
    assert continuity.begin(resumed=False, now=100.0) == 0
    script = tag(18, 0, b"\x02\x00\x00metadata")
    video_config = tag(9, 0, b"\x17\x00\x00\x00\x00config")
    audio_config = tag(8, 0, b"\xaf\x00config")
    video = tag(9, 100, b"\x27\x01\x00\x00\x00frame-a")
    audio = tag(8, 42, b"\xaf\x01sound-a")
    for value in (script, video_config, audio_config, video, audio):
        assert continuity.accept(value, now=100.1) == value

    # 重开连接用去 2.5 秒，首份媒体又等了 100 毫秒，两者都应计入实际停顿。
    assert continuity.begin(resumed=True, now=102.6) == 2500
    assert continuity.accept(script, now=102.6) is None
    assert continuity.accept(video_config, now=102.6) is None
    assert continuity.accept(audio_config, now=102.6) is None
    resumed_audio = continuity.accept(tag(8, 0, b"\xaf\x01sound-b"), now=102.7)
    resumed_video = continuity.accept(tag(9, 55, b"\x27\x01\x00\x00\x00frame-b"), now=102.8)
    assert resumed_audio is not None
    assert continuity.inserted_gap_ms == 2600
    assert timestamp(resumed_audio) == 2700
    assert resumed_video is not None
    assert timestamp(resumed_video) == 2755
    assert resumed_audio[11:] == tag(8, 0, b"\xaf\x01sound-b")[11:]
    assert resumed_video[11:] == tag(9, 55, b"\x27\x01\x00\x00\x00frame-b")[11:]


@pytest.mark.parametrize(("kind", "track", "codec"), [(9, "video", b"\x17"), (8, "audio", b"\xaf")])
def test_reconnect_requires_same_decoder_configuration(kind: int, track: str, codec: bytes) -> None:
    continuity = FlvContinuity()
    continuity.begin(resumed=False, now=1.0)
    continuity.accept(tag(kind, 0, codec + b"\x00config-a"), now=1.0)
    continuity.accept(tag(9, 42, b"\x17\x01\0\0\0frame"), now=1.1)
    continuity.begin(resumed=True, now=2.0)
    with pytest.raises(FlvConfigurationChanged, match="解码配置变化") as raised:
        continuity.accept(tag(kind, 0, codec + b"\x00config-b"), now=2.0)
    assert raised.value.track == track
    assert continuity.last_arrival == 1.1


@pytest.mark.parametrize("audio_first", [False, True])
def test_back_to_back_reconnections_ignore_header_clocks(audio_first: bool) -> None:
    timeline = FlvContinuity()
    timeline.begin(resumed=False, now=1.0)
    config = b"\x17\x00\0\0\0avc"
    audio = b"\xaf\x00aac"
    frame = b"\x17\x01\0\0\x37frame"
    sound = b"\xaf\x01audio"
    for header in (tag(9, 900000, config), tag(8, 800000, audio), tag(18, 700000, b"script")):
        assert timeline.accept(header, now=1.0) == header
        assert not media_track(header)
    assert (timeline.max_timestamp, timeline.last_arrival) == (None, None)
    timeline.accept(tag(9, 20000, frame), now=2.0)
    timeline.accept(tag(8, 20020, sound), now=2.1)
    for extra in (tag(9, 999999, config), tag(9, 700000, b"\x17\x02\0\0\0")):
        assert timeline.accept(extra, now=2.9) == extra
        assert not media_track(extra)
    assert timeline.max_timestamp == 20020
    assert timeline.last_arrival == 2.1

    for raw, opened, arrived, expected in (
        (404766, 6.1, 6.6, 24520),
        (406163, 10.7, 11.2, 29047),
    ):
        assert timeline.begin(resumed=True, now=opened) == 4000
        for header in (tag(9, 0, config), tag(8, 123456, audio)):
            assert timeline.accept(header, now=opened + 0.25) is None
        assert timeline.original_start is None
        first = tag(8, raw, sound) if audio_first else tag(9, raw, frame)
        second = tag(9, raw + 27, frame) if audio_first else tag(8, raw + 27, sound)
        left = timeline.accept(first, now=arrived)
        right = timeline.accept(second, now=arrived + 0.1)
        assert left is not None
        assert right is not None
        assert timestamp(left) == expected
        assert timestamp(right) == expected + 27
        assert left[11:] == first[11:]
        assert right[11:] == second[11:]
        assert timeline.inserted_gap_ms == 4500
        assert timeline.max_timestamp == expected + 27
        marker = tag(18, 0, b"subsequent script")
        assert timeline.accept(marker, now=arrived + 0.5) == marker


def test_empty_reconnection_does_not_advance_either_clock() -> None:
    continuity = FlvContinuity()
    config = tag(8, 0, b"\xaf\x00config")
    continuity.accept(config, now=1.0)
    continuity.accept(tag(8, 900, b"\xaf\x01original"), now=2.0)
    continuity.begin(resumed=True, now=5.0)
    assert continuity.accept(config, now=7.0) is None
    assert continuity.begin(resumed=True, now=9.0) == 7000
    first = continuity.accept(tag(8, 710000, b"\xaf\x01audio"), now=10.0)
    assert first is not None
    assert timestamp(first) == 8900


def test_reconnect_never_reuses_timestamp_or_accepts_overflow() -> None:
    continuity = FlvContinuity()
    continuity.begin(resumed=False, now=1.0)
    continuity.accept(tag(9, 0, b"\x17\x00config"), now=1.0)
    continuity.accept(tag(9, 0xFFFFFFFF, b"\x27\x01frame"), now=1.0)
    with pytest.raises(FlvContinuityError, match="时间戳溢出"):
        continuity.begin(resumed=True, now=1.0)


def test_reconnected_flv_tags_remain_one_decodable_stream(tmp_path: Path) -> None:
    """两次从零开始的真实 FLV，经同管道续接后仍只有一套可解码音视频轨。"""

    def encode(name: str, frequency: int) -> bytes:
        target = tmp_path / name
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=160x90:rate=20:duration=1",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={frequency}:duration=1",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-g",
                "20",
                "-bf",
                "0",
                "-c:a",
                "aac",
                "-f",
                "flv",
                str(target),
            ],
            check=True,
            timeout=15,
        )
        return target.read_bytes()

    def tags(raw: bytes) -> list[bytes]:
        result: list[bytes] = []
        offset = 13
        while offset + 11 <= len(raw):
            size = int.from_bytes(raw[offset + 1 : offset + 4])
            end = offset + 11 + size + 4
            if end > len(raw):
                break
            result.append(raw[offset:end])
            offset = end
        return result

    first, second = encode("first.flv", 440), encode("second.flv", 880)
    continuity = FlvContinuity()
    continuity.begin(resumed=False, now=1.0)
    parts = [first[:13]]
    for value in tags(first):
        normalized = continuity.accept(value, now=1.0)
        assert normalized is not None
        parts.append(normalized)
    continuity.begin(
        resumed=True, now=continuity.last_arrival + 2.0 if continuity.last_arrival else 3.0
    )
    for value in tags(second):
        normalized = continuity.accept(value, now=3.0)
        if normalized is not None:
            parts.append(normalized)
    stitched = tmp_path / "stitched.flv"
    stitched.write_bytes(b"".join(parts))
    output = tmp_path / "stitched.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-fflags",
            "+discardcorrupt",
            "-i",
            str(stitched),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            str(output),
        ],
        check=True,
        timeout=15,
    )
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(output), "-f", "null", "-"],
        check=True,
        timeout=15,
    )
    probe = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type",
            "-of",
            "json",
            str(output),
        ],
        timeout=15,
    )
    import json

    data = json.loads(probe)
    assert [stream["codec_type"] for stream in data["streams"]] == ["video", "audio"]
    assert 3.5 < float(data["format"]["duration"]) < 4.5
