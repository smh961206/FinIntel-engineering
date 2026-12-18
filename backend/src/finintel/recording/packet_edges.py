"""用相邻已关闭分片的包时间判断轻微边界重叠，拒绝重播、倒序和缺轨。"""

import json
import subprocess
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class Edge:
    first: Decimal
    last: Decimal
    duration: Decimal
    stream: int


def edges(path: Path) -> dict[str, Edge]:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 128 * 1024**2:
        raise ValueError("分片不可核验")
    fmt = {".ts": "mpegts", ".mkv": "matroska"}[path.suffix]
    raw = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-f",
            fmt,
            "-show_entries",
            "packet=codec_type,stream_index,pts_time,dts_time,duration_time,flags",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=3,
    )
    if raw.stderr:
        raise ValueError("分片读取异常")
    tracks: dict[str, Edge] = {}
    for packet in json.loads(raw.stdout)["packets"]:
        kind = packet["codec_type"]
        prior = tracks.get(kind)
        pts = Decimal(packet["pts_time"]) * 1000
        duration = Decimal(packet["duration_time"]) * 1000
        stream = packet["stream_index"]
        if (
            kind not in ("audio", "video")
            or "C" in packet["flags"]
            or not 0 < duration <= 1000
            or not pts.is_finite()
            or (prior and (prior.stream != stream or prior.last >= pts))
            or (not prior and kind == "video" and "K" not in packet["flags"])
            or (path.suffix == ".ts" and packet["dts_time"] != packet["pts_time"])
        ):
            raise ValueError("音视频包顺序不可信")
        tracks[kind] = Edge(prior.first if prior else pts, pts, duration, stream)
    if set(tracks) != {"audio", "video"}:
        raise ValueError("缺少音视频轨")
    return tracks


def aligned(previous: Path, current: Path, left: int, prior_end: int) -> bool:
    """时间单位为毫秒。TS 封装的 1.4 秒偏移只用于核对，绝不改写媒体。"""
    try:
        a, b = edges(previous), edges(current)
        shift = 1400 if current.suffix == ".ts" else 0
        if abs(b["video"].first - shift - left) > 1:
            return False
        if abs(a["video"].last + a["video"].duration - shift - prior_end) > 5:
            return False
        for kind, prev in a.items():
            diff = b[kind].first - prev.last
            if prev.stream != b[kind].stream or diff <= 0 or abs(diff - prev.duration) > 5:
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, subprocess.SubprocessError):
        return False
