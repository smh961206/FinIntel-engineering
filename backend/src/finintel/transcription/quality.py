"""保持音频长度与顺序的可复核 ASR 音量增强候选。"""

import hashlib
import math
import sys
from array import array
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AudioQuality:
    rms_dbfs: float | None
    peak_dbfs: float | None
    gain_db: float
    request_sha256: str


def enhance_pcm16(wav: bytes) -> tuple[bytes, AudioQuality]:
    """输入已由封存 WAV 校验器验证，只在内存中放大，保留原文件和时间。"""
    if len(wav) <= 44 or (len(wav) - 44) % 2:
        raise ValueError("无效 PCM16 音频")
    samples = array("h")
    samples.frombytes(wav[44:])
    if sys.byteorder != "little":
        samples.byteswap()
    peak = max(map(abs, samples))
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
    rms_dbfs = 20 * math.log10(rms / 32768) if rms else None
    peak_dbfs = 20 * math.log10(peak / 32768) if peak else None
    # 目标 -20 dBFS，最多提升 12 dB，输出峰值不超过 -1 dBFS。
    # 对接近数字静音的输入维持原值，避免只将底噪放大。
    gain = 1.0
    if rms_dbfs is not None and rms_dbfs >= -60 and peak:
        gain = max(1.0, min(10 ** (12 / 20), 3276.8 / rms, 29204 / peak))
    result = wav
    if gain > 1.0:
        pcm = array("h", (round(sample * gain) for sample in samples))
        if sys.byteorder != "little":
            pcm.byteswap()
        result = wav[:44] + pcm.tobytes()
    return result, AudioQuality(
        rms_dbfs=rms_dbfs,
        peak_dbfs=peak_dbfs,
        gain_db=20 * math.log10(gain),
        request_sha256=hashlib.sha256(result).hexdigest(),
    )
