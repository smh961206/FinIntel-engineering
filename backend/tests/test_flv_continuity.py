"""同进程 FLV 上游换线的时间轴与编解码配置门禁。"""

import subprocess
from pathlib import Path

import pytest

from finintel.recording.flv_continuity import (
    FlvContinuity,
    FlvContinuityError,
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

    # 上游从最后一次收包到重新提供首帧间隔 2.5 秒；新连接自己的配置头不得
    # 再次写入同一个 FLV 管道，媒体正文原样保留但时间戳接到旧终点之后。
    assert continuity.begin(resumed=True, now=102.6) == 2500
    assert continuity.accept(script, now=102.6) is None
    assert continuity.accept(video_config, now=102.6) is None
    assert continuity.accept(audio_config, now=102.6) is None
    resumed_audio = continuity.accept(tag(8, 0, b"\xaf\x01sound-b"), now=102.7)
    resumed_video = continuity.accept(tag(9, 55, b"\x27\x01\x00\x00\x00frame-b"), now=102.8)
    assert resumed_audio is not None
    assert timestamp(resumed_audio) == 2600
    assert resumed_video is not None
    assert timestamp(resumed_video) == 2655
    assert resumed_audio[11:] == tag(8, 0, b"\xaf\x01sound-b")[11:]
    assert resumed_video[11:] == tag(9, 55, b"\x27\x01\x00\x00\x00frame-b")[11:]


def test_reconnect_requires_same_decoder_configuration() -> None:
    continuity = FlvContinuity()
    continuity.begin(resumed=False, now=1.0)
    continuity.accept(tag(9, 0, b"\x17\x00config-a"), now=1.0)
    continuity.begin(resumed=True, now=2.0)
    with pytest.raises(FlvContinuityError, match="解码配置变化"):
        continuity.accept(tag(9, 0, b"\x17\x00config-b"), now=2.0)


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
