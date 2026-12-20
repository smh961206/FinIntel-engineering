"""用相邻已关闭分片的包时间判断轻微边界重叠，拒绝重播、倒序和缺轨。"""

import json
import subprocess
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any


@dataclass(frozen=True)
class Edge:
    first: Decimal
    last: Decimal
    duration: Decimal
    stream: int
    first_dts: Decimal | None = None
    last_dts: Decimal | None = None


def _reordered_video(
    packets: list[dict[str, Any]], stream: int, *, allow_missing_prefix_dts: bool = False
) -> Edge:
    """核验带 B 帧的 H.264 TS/MKV。解码顺序看 DTS，展示边界看 PTS 极值。"""
    decode: list[Decimal] = []
    display: dict[Decimal, Decimal | None] = {}
    missing_prefix_dts = False
    for packet in packets:
        pts = Decimal(packet["pts_time"]) * 1000
        raw_dts = packet.get("dts_time")
        dts = Decimal(raw_dts) * 1000 if raw_dts is not None else None
        if dts is None:
            if not allow_missing_prefix_dts or decode:
                raise ValueError("视频包顺序不可信")
            missing_prefix_dts = True
        duration = Decimal(packet["duration_time"]) * 1000 if "duration_time" in packet else None
        if (
            not pts.is_finite()
            # B 帧只要求展示时间不早于解码时间。直播编码器在重排窗口边界
            # 可以出现大于一秒的 PTS 前跳；这属于真实展示间隔，不是倒序。
            or (dts is not None and (not dts.is_finite() or pts < dts))
            or (duration is not None and not 0 < duration <= 1000)
            or packet["stream_index"] != stream
            or "C" in packet["flags"]
            or (not display and "K" not in packet["flags"])
            # Matroska 对最前面的参考帧可能省略未推导的 DTS；一旦出现 DTS，
            # 后续帧必须完整且严格递增。
            or (decode and (dts is None or dts <= decode[-1]))
            or pts in display
        ):
            raise ValueError("视频包顺序不可信")
        if dts is not None:
            decode.append(dts)
        display[pts] = duration
    if not decode:
        raise ValueError("缺少可核验的解码时间")
    ordered = sorted(display)
    if not ordered or ordered[0] != next(iter(display)):
        raise ValueError("首关键帧不是展示起点")
    duration = display[ordered[-1]]
    if duration is None:
        # 部分 TS 不携带视频包时长。仅在两种时序均有稳定帧间隔时用于边界核验。
        if len(decode) < 16:
            raise ValueError("缺少足够的视频包")
        steps = [b - a for a, b in pairwise(decode)]
        presentation = [b - a for a, b in pairwise(ordered)]
        duration = median(steps)
        # 真实直播低帧率编码会在约 60 ms 周期内出现 57～70 ms 的
        # 调度抖动。按周期比例限制容差，仍远小于一个完整帧周期。
        tolerance = max(Decimal(5), min(Decimal(12), duration / 5))
        for intervals in (steps, presentation):
            if not 5 <= duration <= 200 or sum(
                abs(t - duration) <= tolerance for t in intervals
            ) * 10 < 9 * len(intervals):
                raise ValueError("无法确认分片帧间隔")
    return Edge(
        ordered[0],
        ordered[-1],
        duration,
        stream,
        None if missing_prefix_dts else decode[0],
        None if missing_prefix_dts else decode[-1],
    )


def _audio_edge(
    packets: list[dict[str, Any]], *, allow_missing_duration: bool, require_matching_dts: bool
) -> Edge:
    """核验单音轨；仅 MKV 首尾缺失时长时按同轨帧节奏推导。"""
    if not packets:
        raise ValueError("缺少音轨")
    stream = packets[0]["stream_index"]
    stamps: list[Decimal] = []
    durations: list[Decimal | None] = []
    for packet in packets:
        pts = Decimal(packet["pts_time"]) * 1000
        if (
            packet["codec_type"] != "audio"
            or packet["stream_index"] != stream
            or "C" in packet["flags"]
            or not pts.is_finite()
            or (stamps and stamps[-1] >= pts)
            or (require_matching_dts and packet.get("dts_time") != packet.get("pts_time"))
        ):
            raise ValueError("音频包顺序不可信")
        stamps.append(pts)
        raw = packet.get("duration_time")
        if raw is None:
            if not allow_missing_duration:
                raise ValueError("音频包缺少时长")
            durations.append(None)
            continue
        duration = Decimal(raw) * 1000
        if not duration.is_finite() or not 0 < duration <= 1000:
            raise ValueError("音频包时长不可信")
        durations.append(duration)
    known = [duration for duration in durations if duration is not None]
    if not known:
        raise ValueError("音频包缺少可核验时长")
    cadence = median(known)
    if not cadence.is_finite() or not 0 < cadence <= 1000:
        raise ValueError("音频帧节奏不可信")
    for index, missing in enumerate(durations):
        if missing is not None:
            continue
        gaps = []
        if index:
            gaps.append(stamps[index] - stamps[index - 1])
        if index + 1 < len(stamps):
            gaps.append(stamps[index + 1] - stamps[index])
        if not any(abs(gap - cadence) <= 5 for gap in gaps):
            raise ValueError("音频缺失时长无法核验")
        durations[index] = cadence
    return Edge(stamps[0], stamps[-1], durations[-1] or cadence, stream)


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
            "packet=codec_type,stream_index,pts_time,dts_time,duration_time,flags:"
            "stream=index,codec_name,has_b_frames",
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
    probe = json.loads(raw.stdout)
    packets = probe["packets"]
    streams = [s for s in probe["streams"] if s["codec_name"] == "h264"]
    if path.suffix in (".ts", ".mkv") and len(streams) == 1 and streams[0]["has_b_frames"] > 0:
        tracks["video"] = _reordered_video(
            [p for p in packets if p["codec_type"] == "video"],
            streams[0]["index"],
            allow_missing_prefix_dts=path.suffix == ".mkv",
        )
        packets = [p for p in packets if p["codec_type"] != "video"]
    audio = [p for p in packets if p["codec_type"] == "audio"]
    if audio:
        tracks["audio"] = _audio_edge(
            audio,
            allow_missing_duration=path.suffix == ".mkv",
            require_matching_dts=path.suffix == ".ts",
        )
        packets = [p for p in packets if p["codec_type"] != "audio"]
    for packet in packets:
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
            # B 帧展示顺序的相邻 PTS 可因重排出现一个帧节奏的偏差，DTS 仍须保持
            # 连续。以帧时长的有界比例判断，不能把真实重复或大段缺失当成抖动。
            tolerance = (
                # 换线后的首个参考帧可能落在相邻帧周期的中间。允许到约
                # 2/3 帧周期的偏差，覆盖真实 28～30 毫秒边界，同时仍拒绝
                # 重复帧、整帧缺失和更大的播放时间跳变。
                max(Decimal(5), min(Decimal(35), prev.duration * Decimal(2) / Decimal(3)))
                if kind == "video"
                else Decimal(5)
            )
            if prev.stream != b[kind].stream or diff <= 0 or abs(diff - prev.duration) > tolerance:
                return False
            first_dts = b[kind].first_dts
            if first_dts is not None or prev.last_dts is not None:
                if first_dts is None or prev.last_dts is None:
                    return False
                elapsed = first_dts - prev.last_dts
                # 仅带 B 帧的 TS 可出现解码调度抖动。两轨 PTS 和 CSV 仍须通过原校验。
                if elapsed <= 0 or abs(elapsed - prev.duration) > tolerance:
                    return False
        return True
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, subprocess.SubprocessError):
        return False
