"""独立录像与最后一个已派发 TS 逐包比对。只在唯一连续的接头之后取样。"""

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from uuid import UUID

from .access import VerifiedClip
from .audio import AudioSegment, pcm_segment


@dataclass(frozen=True)
class Track:
    rate: int
    channels: int
    points: tuple[Fraction, ...]
    hashes: tuple[str, ...]

    @property
    def frame(self) -> Fraction:
        return Fraction(1024, self.rate)


def _run(tool: str, fmt: str, data: bytes | VerifiedClip, *args: str) -> bytes:
    result = subprocess.run(
        [
            tool,
            "-v",
            "error",
            *(["-xerror", "-nostdin"] if tool == "ffmpeg" else []),
            "-threads",
            "1",
            "-protocol_whitelist",
            "pipe",
            "-f",
            fmt,
            "-i",
            "pipe:0",
            *args,
        ],
        input=data if isinstance(data, bytes) else None,
        stdin=data.rewind() if isinstance(data, VerifiedClip) else None,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        timeout=12,
        check=True,
    )
    if result.stderr:
        raise ValueError("封存音轨解析异常")
    return result.stdout


def _track(fmt: str, data: bytes | VerifiedClip) -> Track:
    # MKV 为裸 AAC，TS 多一层 ADTS。统一包头后再比对同一序列，禁止仅匹配末包。
    probe = json.loads(
        _run(
            "ffprobe",
            fmt,
            data,
            "-select_streams",
            "a",
            "-show_entries",
            "stream=codec_name,profile,sample_rate,channels,time_base:packet=pts,duration,flags",
            "-of",
            "json",
        )
    )
    (stream,) = probe["streams"]
    rate = int(stream["sample_rate"])
    channels = int(stream["channels"])
    packets = probe["packets"]
    unit = Fraction(stream["time_base"])
    frame = Fraction(1024, rate)
    if (
        stream["codec_name"] != "aac"
        or stream["profile"] != "LC"
        or rate not in (44100, 48000)
        or channels not in (1, 2)
        or unit != Fraction(1, 90000 if fmt == "mpegts" else 1000)
        or not 1 <= len(packets) <= 4500
        or any("C" in p["flags"] for p in packets)
    ):
        raise ValueError("未核验的编码、坏包或时基")
    for index, packet in enumerate(packets):
        if "duration" in packet:
            if abs(packet["duration"] * unit - frame) > unit:
                raise ValueError("未核验的编码、坏包或时基")
            continue
        # FFprobe 6.1 可能省略 MKV 首包时长。须同时证明下一包间距和首帧样本数。
        if (
            fmt != "matroska"
            or index != 0
            or len(packets) < 2
            or abs((packets[1]["pts"] - packet["pts"]) * unit - frame) > unit
        ):
            raise ValueError("音频包时长缺失")
        decoded = json.loads(
            _run(
                "ffprobe",
                fmt,
                data,
                "-select_streams",
                "a",
                "-read_intervals",
                "%+#1",
                "-show_entries",
                "frame=pts,nb_samples",
                "-of",
                "json",
            )
        ).get("frames", [])
        if (
            len(decoded) != 1
            or decoded[0].get("pts") != packet["pts"]
            or decoded[0].get("nb_samples") != 1024
        ):
            raise ValueError("首帧样本或时间戳无法核验")
    points = tuple(p["pts"] * unit for p in packets)
    hashes = _run(
        "ffmpeg",
        fmt,
        data,
        "-map",
        "0:a:0",
        "-c:a",
        "copy",
        "-bsf:a",
        "aac_adtstoasc",
        "-f",
        "framehash",
        "-hash",
        "sha256",
        "pipe:1",
    )
    ids = tuple(
        line.split(",")[5].strip()
        for line in hashes.decode("ascii").splitlines()
        if line and not line.startswith("#")
    )
    if len(ids) != len(points) or any(len(h) != 64 for h in ids):
        raise ValueError("音频包数量或摘要异常")
    return Track(rate, channels, points, ids)


def match_tail(
    source: Track, video: Track, packet_end: Fraction, *, previous: Track | None = None
) -> int:
    # 只允许从末片内开始补音。前片用于证明接头，不能跳过前片中未登记的包。
    boundary = 0
    if previous is not None:
        if (previous.rate, previous.channels) != (video.rate, video.channels):
            raise ValueError("跨片编码变化")
        boundary = len(previous.hashes)
        video = Track(
            video.rate,
            video.channels,
            previous.points + video.points,
            previous.hashes + video.hashes,
        )
    n = len(source.hashes)
    if (source.rate, source.channels) != (video.rate, video.channels) or n < 3:
        raise ValueError("接头编码不一致或锚点不足")
    if abs(source.points[-1] + source.frame - packet_end) > Fraction(1, 90000):
        raise ValueError("TS 与最后登记音频的包终点不符")
    hits = [
        i
        for i in range(n, len(video.hashes) + 1)
        if video.hashes[i - 1] == source.hashes[-1] and video.hashes[i - n : i] == source.hashes
    ]
    if len(hits) != 1:
        raise ValueError("无法唯一定位 TS 尾包")
    stop = hits[0]
    if stop < boundary:
        raise ValueError("接头早于末片")
    for points in (source.points, video.points[stop - n :]):
        if any(
            abs(t - points[0] - i * source.frame) > Fraction(2, 1000) for i, t in enumerate(points)
        ):
            raise ValueError("接头存在时间跳变")
    if (len(video.hashes) - stop) * source.frame > 60:
        raise ValueError("超出单批音频上限")
    return stop - boundary


@dataclass(frozen=True)
class Supplement:
    audio: AudioSegment
    packets: int
    offset: int
    origin: str


def extract_tail(
    run_id: UUID,
    seq: int,
    start_ms: int,
    end_ms: int,
    packet_end: Fraction,
    ts: bytes,
    mkv: bytes | VerifiedClip,
    *,
    check_idle: Callable[[], None],
    previous: bytes | VerifiedClip | None = None,
) -> Supplement | None:
    """按 AAC 帧裁剪后转采样。原始媒体、历史样本和视频时钟均保持不变。"""
    check_idle()
    source = _track("mpegts", ts)
    check_idle()
    video = _track("matroska", mkv)
    prior = None
    if previous is not None:
        check_idle()
        prior = _track("matroska", previous)
    offset = match_tail(source, video, packet_end, previous=prior)
    count = len(video.hashes) - offset
    if not count:
        return None
    check_idle()
    # 解码整片保留 AAC 上下文。先验证原生每帧，再以原生样本编号截取。
    frames = json.loads(
        _run(
            "ffprobe",
            "matroska",
            mkv,
            "-select_streams",
            "a:0",
            "-show_entries",
            "frame=pts,nb_samples,sample_rate",
            "-of",
            "json",
        )
    )["frames"]
    if len(frames) != len(video.points) or any(
        f["nb_samples"] != 1024 or Fraction(f["pts"], 1000) != t
        for f, t in zip(frames, video.points, strict=True)
    ):
        raise ValueError("录像解码帧与包时钟不符")
    check_idle()
    pcm = _run(
        "ffmpeg",
        "matroska",
        mkv,
        "-map",
        "0:a:0",
        "-af",
        f"atrim=start_sample={offset * 1024}",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-t",
        "61",
        "-f",
        "s16le",
        "pipe:1",
    )
    if abs(len(pcm) // 2 - count * video.frame * 16000) > 1:
        raise ValueError("尾音样本数不符")
    audio = pcm_segment(run_id, seq, start_ms, pcm)
    if audio.end_ms > end_ms:
        raise ValueError("补充片超出录像终点")
    digest = mkv.digest if isinstance(mkv, VerifiedClip) else hashlib.sha256(mkv).hexdigest()
    return Supplement(audio, count, offset, digest)
