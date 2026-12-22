"""对已解码 PCM 做停顿检测，所有切点为原始采样偏移，不丢弃静音。"""

from __future__ import annotations

import io
import itertools
import re
import subprocess
import sys
import wave
from array import array
from dataclasses import replace

from .audio import AudioSegment

RATE = 16000
VERSION = "pause-v1"


def pauses(pcm: bytes) -> list[tuple[int, int]]:
    """按录音底噪与峰值设门限。返回静音起止样本，噪声过强时宁可不切。"""
    if not pcm or len(pcm) % 2 or len(pcm) > 120 * RATE:
        raise ValueError("PCM 长度不合法")
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    peaks = sorted(max(map(abs, samples[i : i + 320])) for i in range(0, len(samples), 320))
    high = peaks[9 * len(peaks) // 10]
    floor = peaks[len(peaks) // 10]
    if high < 120 or floor * 4 > high:
        return []
    threshold = max(36, min(high // 6, max(high // 12, floor * 3)))
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-af",
            f"highpass=f=150,silencedetect=n={threshold / RATE / 2:.7f}:d=0.28",
            "-f",
            "null",
            "-",
        ],
        input=pcm,
        stderr=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        timeout=8,
        check=True,
    )
    events = re.findall(rb"silence_(start|end):\s*([0-9.eE+-]+)", result.stderr)
    out = []
    start = None
    for key, value in events:
        at = min(len(samples), round(float(value) * RATE))
        if key == b"start":
            start = at
        elif start is not None and at > start:
            out.append((start, at))
            start = None
    return out


def split_points(count: int, quiet: list[tuple[int, int]]) -> list[int]:
    # 停顿末端保留 120 ms 前导，避免切掉轻声辅音。优先长停顿。
    cuts = [0, count]
    for start, end in sorted(quiet, key=lambda pair: pair[0] - pair[1]):
        cut = (end // 16 - 120) * 16
        if (
            RATE // 3 <= start < cut < end <= count
            and min(abs(cut - t) for t in cuts) >= RATE * 3
            and count - end >= RATE // 2
        ):
            cuts.append(cut)
        if len(cuts) >= 8:
            break
    return sorted(cuts)


def divide(source: AudioSegment, points: list[int], seq: int) -> list[AudioSegment]:
    if (
        not points
        or points[0] != 0
        or points[-1] != source.sample_count
        or len(source.wav) != 44 + 2 * source.sample_count
        or len(points) > 10
        or any(t % 16 for t in points[:-1])
    ):
        raise ValueError("分片计划与音频不符")
    result: list[AudioSegment] = []
    for a, b in itertools.pairwise(points):
        if b <= a:
            raise ValueError("无效分片区间")
        f = io.BytesIO()
        with wave.open(f, "wb") as writer:
            writer.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            writer.writeframes(source.wav[44 + a * 2 : 44 + b * 2])
        result.append(
            replace(
                source,
                seq=seq + len(result),
                start_ms=source.start_ms + a // 16,
                sample_count=b - a,
                wav=f.getvalue(),
            )
        )
    return result


def speech_edges(pcm: bytes) -> list[int]:
    """在短片内以 20 ms 帧能量检查更短的停顿。仅返回实际低能量间隔之后的候选位置。"""
    raw = array("h", pcm)
    if sys.byteorder != "little":
        raw.byteswap()
    powers = [sum(x * x for x in raw[j : j + 320]) // 320 for j in range(0, len(raw), 320)]
    if not powers:
        return []
    ranked = sorted(powers)
    upper = ranked[9 * len(powers) // 10]
    low = ranked[len(powers) // 10]
    threshold = min(upper // 8, max(upper // 40, low * 5, 1200))
    # 短发言不足片长一成时，P90 仍是环境声。用持续高能帧重新估计
    # 门限，拒绝孤立的碰撞声。普通片沿用原来的低音量分句策略。
    sustained = ranked[98 * len(powers) // 100]
    if len(powers) >= 250 and sustained >= max(2000, upper * 9, low * 36):
        upper = sustained
        threshold = max(upper // 12, low * 9, 1200)
    active = [i for i, power in enumerate(powers) if power > threshold]
    if not active or upper < 2000 or low * 4 > upper:
        return []
    sections: list[list[int]] = []
    for idx in active:
        if not sections or idx - sections[-1][1] > 8:
            sections.append([idx, idx])
        else:
            sections[-1][1] = idx
    intervals = [(a, b) for a, b in sections if b - a >= 4]
    if not intervals:
        return []
    result = [intervals[0][0] * 20]
    # 以停顿长度排序。过近或过短的后继开口不作为新句起点。
    for width, at in sorted(
        ((a - b, a * 20) for (_, b), (a, _) in itertools.pairwise(intervals)), reverse=True
    ):
        if width >= 12 and min(abs(at - t) for t in result) >= 600:
            result.append(at)
    return result
