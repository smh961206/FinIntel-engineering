"""在已关闭录像内核验双轨实际展示时间缺口，独立于外层分片区间。"""

import json
import logging
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any

from .lease import Video
from .session import Gap

MEDIA_DISCONTINUITY = "MEDIA_DISCONTINUITY"
MIN_GAP_MS = 250
MAX_AUDIO_JOIN_MS = 100
logger = logging.getLogger(__name__)


def _packet_ranges(path: Path) -> dict[str, list[tuple[Decimal, Decimal]]]:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 128 * 1024**2:
        raise ValueError("录像包证据不可读取")
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-f",
            "matroska",
            "-show_entries",
            "packet=codec_type,pts_time,duration_time,flags,stream_index",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=10,
    )
    if result.stderr:
        raise ValueError("录像包证据读取异常")
    packets = json.loads(result.stdout)["packets"]
    ranges = {}
    for track in ("audio", "video"):
        items = []
        streams = set()
        for packet in packets:
            if packet.get("codec_type") != track:
                continue
            streams.add(packet["stream_index"])
            if len(streams) != 1 or "C" in packet["flags"]:
                raise ValueError("录像包异常或轨道不唯一")
            start = Decimal(packet["pts_time"]) * 1000
            duration = (
                Decimal(packet["duration_time"]) * 1000
                if packet.get("duration_time") not in (None, "N/A")
                else None
            )
            if not start.is_finite() or (
                duration is not None and (not duration.is_finite() or duration <= 0)
            ):
                raise ValueError("录像包时间戳无效")
            items.append((start, duration))
        if not items:
            raise ValueError("录像包证据缺少音视频轨")
        items.sort(key=lambda item: item[0])
        known = [duration for _, duration in items if duration is not None and duration <= 1000]
        if not known:
            known = [b[0] - a[0] for a, b in pairwise(items) if 0 < b[0] - a[0] <= 1000]
        if not known:
            raise ValueError("录像轨道无法核验包时长")
        cadence = median(known)
        # 极长声明时长可能横跨空档。缺失/异常时长只用该片同轨正常包节奏。
        ranges[track] = [
            (start, start + (duration if duration is not None and duration <= 1000 else cadence))
            for start, duration in items
        ]
    return ranges


def _intersections(
    a: Sequence[tuple[int, int]], b: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    result = []
    i = j = 0
    while i < len(a) and j < len(b):
        left, right = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if right - left >= MIN_GAP_MS:
            result.append((left, right))
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1
    return result


def _continuous_audio(
    previous: Sequence[tuple[Decimal, Decimal]],
    following: Sequence[tuple[Decimal, Decimal]],
    start: int,
    end: int,
) -> bool:
    """两侧各取最多 16 个音频包，限制帧长及毫秒容器舍入，不能靠两端外推填空。"""
    if not previous or not following or not 0 < end - start <= MAX_AUDIO_JOIN_MS:
        return False
    packets = [*previous[-16:], *following[:16]]
    if packets[0][0] > start or packets[-1][1] < end:
        return False
    cadence = median([b - a for a, b in packets])
    return (
        5 <= cadence <= 60
        and all(abs(b - a - cadence) <= 2 for a, b in packets)
        and all(abs(right[0] - left[1]) <= 2 for left, right in pairwise(packets))
    )


def scan_media_gaps(
    folder: Path,
    videos: Sequence[Video],
    origin: int,
    *,
    audio_joins: list[list[int]] | None = None,
    check_idle: Callable[[], None] | None = None,
) -> tuple[Gap, ...]:
    """交集才表示音视频均未覆盖。视频低帧率或单轨节奏变化不会误报双轨断流。"""
    last: dict[str, Decimal] = {}
    gaps: dict[str, list[tuple[int, int]]] = {"audio": [], "video": []}
    coverage: list[tuple[int, int]] = []
    prior_audio: list[tuple[Decimal, Decimal]] = []
    for video in videos:
        if check_idle:
            check_idle()
        tracks = _packet_ranges(folder / video.name)
        if audio_joins is not None and coverage:
            left, right = coverage[-1][1], video.start_ms
            if _continuous_audio(prior_audio, tracks["audio"], left - origin, right - origin):
                audio_joins.append([left, right])
        prior_audio = tracks["audio"][-16:]
        if coverage and coverage[-1][1] == video.start_ms:
            coverage[-1] = (coverage[-1][0], video.end_ms)
        else:
            coverage.append((video.start_ms, video.end_ms))
        for track, packets in tracks.items():
            for start, end in packets:
                start += origin
                end += origin
                previous = last.get(track)
                if previous is not None and start - previous >= MIN_GAP_MS:
                    left = int(previous.to_integral_value(rounding=ROUND_CEILING))
                    right = int(start.to_integral_value(rounding=ROUND_FLOOR))
                    if right - left >= MIN_GAP_MS:
                        gaps[track].append((left, right))
                last[track] = end if previous is None else max(previous, end)
    # 外层结构性断流已经由 Session.media 登记；只记录落在真实录像区间内的缺口。
    dual = _intersections(gaps["audio"], gaps["video"])
    return tuple(Gap(a, b, MEDIA_DISCONTINUITY, "PTS") for a, b in _intersections(dual, coverage))


def media_gap_evidence(
    folder: Path,
    videos: Sequence[Video],
    origin: int,
    manifest: dict[str, Any],
    *,
    check_idle: Callable[[], None] | None = None,
) -> tuple[Gap, ...]:
    audio_joins: list[list[int]] = []
    try:
        gaps = scan_media_gaps(
            folder, videos, origin, audio_joins=audio_joins, check_idle=check_idle
        )
    except (OSError, ValueError, KeyError, ArithmeticError, subprocess.SubprocessError) as exc:
        # 派生核验故障不能使已收到且经过原封存门禁的录像丢失。
        logger.warning("媒体缺口核验延期 type=%s", type(exc).__name__)
        manifest["media_gap_validation"] = "PENDING"
        return ()
    manifest["media_gap_validation"] = "VERIFIED"
    manifest["media_gaps"] = [asdict(gap) for gap in gaps]
    if audio_joins:
        manifest["audio_joins"] = audio_joins
    return gaps
