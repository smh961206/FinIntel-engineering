from __future__ import annotations

import hashlib
import json
import math
import shutil
import statistics
import struct
import subprocess
import unicodedata
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import (
    AudioComparison,
    ImageSequenceFingerprint,
    PairSignals,
    Thresholds,
    VideoFingerprint,
    VisualComparison,
)

WIDTH = 320
HEIGHT = 180
FPS = 12
DURATION_S = 10
AUDIO_RATE = 16_000
AUDIO_FRAME_SAMPLES = 4_000
AUDIO_ANALYSIS_SAMPLES = 1_024
BAND_CENTERS_HZ = (250, 450, 750, 1200, 1800, 2600, 3600, 5000)

VISUAL_HAMMING_MAX = 8
AUDIO_FRAME_COSINE_MIN = 0.90

_HANN = tuple(
    0.5 * (1.0 - math.cos(2.0 * math.pi * i / (AUDIO_ANALYSIS_SAMPLES - 1)))
    for i in range(AUDIO_ANALYSIS_SAMPLES)
)
_DCT_COS = tuple(
    tuple(math.cos(math.pi * (2 * n + 1) * k / (2 * 32)) for n in range(32)) for k in range(8)
)

_GLYPHS: dict[str, tuple[str, ...]] = {
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "00110", "00110"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "10000", "11110", "00001", "00001", "11110"),
    "6": ("01110", "10000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
}


@dataclass(frozen=True)
class ThemeSpec:
    key: str
    title: str
    subtitle: str
    chart_label: str
    background: tuple[int, int, int]
    accent: tuple[int, int, int]
    warning: tuple[int, int, int]
    tone_rotation: int


THEMES = (
    ThemeSpec(
        key="market",
        title="MARKET 01",
        subtitle="EPS 12.4",
        chart_label="CHART",
        background=(10, 24, 42),
        accent=(34, 181, 216),
        warning=(250, 190, 62),
        tone_rotation=0,
    ),
    ThemeSpec(
        key="macro",
        title="MACRO 02",
        subtitle="CPI 3.2",
        chart_label="CHART",
        background=(24, 15, 38),
        accent=(225, 86, 140),
        warning=(96, 220, 154),
        tone_rotation=3,
    ),
    ThemeSpec(
        key="chips",
        title="CHIPS 03",
        subtitle="REV 28.0",
        chart_label="CHART",
        background=(18, 31, 20),
        accent=(244, 132, 62),
        warning=(115, 191, 255),
        tone_rotation=5,
    ),
)


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(normalized.split())


def text_hash(text: str) -> str:
    return sha256_bytes(normalize_text(text).encode("utf-8"))


def run_checked(command: list[str], *, input_bytes: bytes | None = None) -> bytes:
    completed = subprocess.run(
        command,
        input=input_bytes,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(
            f"command failed ({completed.returncode}): {' '.join(command[:4])}: {stderr[-800:]}"
        )
    return completed.stdout


def stream_sha256(command: list[str]) -> str:
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    digest = hashlib.sha256()
    while chunk := process.stdout.read(1024 * 1024):
        digest.update(chunk)
    stderr = b"" if process.stderr is None else process.stderr.read()
    return_code = process.wait()
    if return_code != 0:
        raise RuntimeError(
            f"stream command failed ({return_code}): {stderr.decode('utf-8', errors='replace')}"
        )
    return digest.hexdigest()


def synthesize_audio(
    path: Path,
    *,
    theme: ThemeSpec,
    duration_s: int = DURATION_S,
    music: bool = False,
) -> None:
    total_samples = duration_s * AUDIO_RATE
    samples = array("h", [0]) * total_samples
    slot_samples = AUDIO_RATE // 4
    envelope_samples = max(1, AUDIO_RATE // 250)
    centers = len(BAND_CENTERS_HZ)
    for sample_index in range(total_samples):
        slot = sample_index // slot_samples
        within = sample_index % slot_samples
        if slot % 6 == 5:
            base = 0.0
        else:
            frequency = BAND_CENTERS_HZ[(slot * 3 + theme.tone_rotation) % centers]
            envelope = min(
                1.0,
                within / envelope_samples,
                (slot_samples - within) / envelope_samples,
            )
            base = 0.52 * envelope * math.sin(2.0 * math.pi * frequency * sample_index / AUDIO_RATE)
        layer = 0.0
        if music:
            music_frequency = BAND_CENTERS_HZ[(slot * 5 + theme.tone_rotation + 2) % centers]
            layer = 0.28 * math.sin(2.0 * math.pi * music_frequency * sample_index / AUDIO_RATE)
        value = max(-1.0, min(1.0, base + layer))
        samples[sample_index] = int(value * 32_767)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(AUDIO_RATE)
        output.writeframes(samples.tobytes())


def _fill_rect(
    frame: bytearray,
    *,
    x: int,
    y: int,
    width: int,
    height: int,
    color: tuple[int, int, int],
) -> None:
    if width <= 0 or height <= 0:
        return
    row = bytes(color) * width
    for row_index in range(max(0, y), min(HEIGHT, y + height)):
        start = (row_index * WIDTH + max(0, x)) * 3
        frame[start : start + len(row)] = row


def _draw_text(
    frame: bytearray,
    *,
    text: str,
    x: int,
    y: int,
    color: tuple[int, int, int],
    scale: int = 2,
) -> None:
    cursor = x
    for character in text:
        glyph = _GLYPHS[character]
        for glyph_y, row in enumerate(glyph):
            for glyph_x, pixel in enumerate(row):
                if pixel == "1":
                    _fill_rect(
                        frame,
                        x=cursor + glyph_x * scale,
                        y=y + glyph_y * scale,
                        width=scale,
                        height=scale,
                        color=color,
                    )
        cursor += 6 * scale


def render_frame(
    theme: ThemeSpec,
    *,
    frame_index: int,
    total_frames: int,
    variant: str,
) -> bytearray:
    background = bytes(theme.background) * (WIDTH * HEIGHT)
    frame = bytearray(background)
    phase = frame_index / max(1, total_frames)
    _fill_rect(frame, x=0, y=0, width=WIDTH, height=28, color=(8, 12, 20))
    _draw_text(frame, text=theme.title, x=10, y=7, color=theme.accent, scale=2)
    _fill_rect(frame, x=10, y=34, width=142, height=104, color=(18, 32, 50))
    _fill_rect(frame, x=14, y=122, width=134, height=2, color=(90, 108, 126))
    for bar in range(6):
        variation = math.sin(phase * 2.0 * math.pi + bar * 0.7 + theme.tone_rotation)
        height = int(28 + 38 * (variation + 1.0) / 2.0)
        color = theme.accent if bar % 2 == 0 else theme.warning
        _fill_rect(
            frame,
            x=20 + bar * 21,
            y=120 - height,
            width=12,
            height=height,
            color=color,
        )
    progress_width = int((WIDTH - 20) * phase)
    _fill_rect(frame, x=10, y=151, width=WIDTH - 20, height=5, color=(42, 55, 70))
    _fill_rect(frame, x=10, y=151, width=progress_width, height=5, color=theme.accent)
    _fill_rect(frame, x=10, y=161, width=118, height=6, color=theme.warning)
    if variant == "subtitle":
        _fill_rect(frame, x=0, y=138, width=WIDTH, height=42, color=(2, 4, 8))
        _draw_text(frame, text=theme.subtitle, x=16, y=151, color=(245, 245, 245), scale=2)
    if variant == "chart":
        _fill_rect(frame, x=170, y=34, width=140, height=128, color=(28, 21, 14))
        _fill_rect(frame, x=178, y=40, width=124, height=2, color=theme.warning)
        _draw_text(frame, text=theme.chart_label, x=180, y=56, color=theme.warning, scale=2)
        for bar in range(5):
            height = 16 + ((bar * 17 + theme.tone_rotation * 5) % 46)
            _fill_rect(
                frame,
                x=184 + bar * 21,
                y=146 - height,
                width=12,
                height=height,
                color=theme.accent if bar % 2 else theme.warning,
            )
    return frame


def encode_visual(
    output_path: Path,
    *,
    theme: ThemeSpec,
    variant: str,
    duration_s: int = DURATION_S,
) -> None:
    total_frames = duration_s * FPS
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert process.stdin is not None
    try:
        for frame_index in range(total_frames):
            process.stdin.write(
                render_frame(
                    theme,
                    frame_index=frame_index,
                    total_frames=total_frames,
                    variant=variant,
                )
            )
    finally:
        process.stdin.close()
    stderr = b"" if process.stderr is None else process.stderr.read()
    return_code = process.wait()
    if return_code != 0:
        raise RuntimeError(
            f"visual encode failed ({return_code}): {stderr.decode('utf-8', errors='replace')}"
        )


def encode_audio(wav_path: Path, m4a_path: Path, *, bitrate: str = "128k") -> None:
    run_checked(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(wav_path),
            "-vn",
            "-c:a",
            "aac",
            "-b:a",
            bitrate,
            "-ar",
            "48000",
            "-ac",
            "2",
            str(m4a_path),
        ]
    )


def mux_media(video_path: Path, audio_path: Path, output_path: Path) -> None:
    run_checked(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video_path),
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )


def reencode_media(source: Path, output: Path) -> None:
    run_checked(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "33",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-ar",
            "44100",
            "-ac",
            "1",
            "-metadata",
            "title=reencoded alternate platform",
            str(output),
        ]
    )


def clip_media(
    source: Path, output: Path, *, start_s: float = 2.0, duration_s: float = 5.0
) -> None:
    run_checked(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            str(start_s),
            "-t",
            str(duration_s),
            "-i",
            str(source),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )


def _probe(path: Path) -> dict[str, Any]:
    payload = run_checked(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height,r_frame_rate",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ]
    )
    parsed = json.loads(payload)
    stream = parsed["streams"][0]
    duration = float(parsed["format"]["duration"])
    return {
        "codec": str(stream["codec_name"]),
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "frame_rate": str(stream["r_frame_rate"]),
        "duration_s": duration,
    }


def _decode_pcm(path: Path) -> array[int]:
    payload = run_checked(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(AUDIO_RATE),
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "pipe:1",
        ]
    )
    samples = array("h")
    samples.frombytes(payload)
    if samples.itemsize != 2:
        raise RuntimeError("unexpected PCM sample width")
    return samples


def _goertzel_power(samples: array[int], start: int, frequency_hz: float) -> float:
    omega = 2.0 * math.pi * frequency_hz / AUDIO_RATE
    coefficient = 2.0 * math.cos(omega)
    previous = 0.0
    before_previous = 0.0
    for offset in range(AUDIO_ANALYSIS_SAMPLES):
        sample = samples[start + offset] / 32_768.0
        value = sample * _HANN[offset] + coefficient * previous - before_previous
        before_previous = previous
        previous = value
    return (
        previous * previous
        + before_previous * before_previous
        - coefficient * previous * before_previous
    )


def audio_feature_frames(samples: array[int]) -> tuple[tuple[float, ...], ...]:
    frames: list[tuple[float, ...]] = []
    for start in range(0, len(samples) - AUDIO_ANALYSIS_SAMPLES + 1, AUDIO_FRAME_SAMPLES):
        powers = [
            max(0.0, _goertzel_power(samples, start, frequency)) for frequency in BAND_CENTERS_HZ
        ]
        norm = math.sqrt(sum(power * power for power in powers))
        if norm <= 1e-12:
            frames.append(tuple(0.0 for _ in powers))
        else:
            frames.append(tuple(power / norm for power in powers))
    return tuple(frames)


def _video_gray_frames(path: Path) -> tuple[bytes, ...]:
    payload = run_checked(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-vf",
            "fps=1,format=gray,scale=32:32:flags=area",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "pipe:1",
        ]
    )
    frame_size = 32 * 32
    if len(payload) == 0 or len(payload) % frame_size != 0:
        raise RuntimeError(f"unexpected gray frame payload length: {len(payload)}")
    return tuple(
        payload[offset : offset + frame_size] for offset in range(0, len(payload), frame_size)
    )


def _image_gray_frame(path: Path) -> bytes:
    payload = run_checked(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            "format=gray,scale=32:32:flags=area",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "pipe:1",
        ]
    )
    if len(payload) != 32 * 32:
        raise RuntimeError(f"unexpected image gray payload length: {len(payload)}")
    return payload


def perceptual_hash(gray_frame: bytes) -> str:
    if len(gray_frame) != 32 * 32:
        raise ValueError("pHash requires a 32x32 grayscale frame")
    rows: list[list[float]] = []
    for u in range(8):
        cos_u = _DCT_COS[u]
        row: list[float] = []
        for x in range(32):
            total = 0.0
            for y in range(32):
                total += gray_frame[y * 32 + x] * cos_u[y]
            row.append(total)
        rows.append(row)
    coefficients: list[float] = []
    for v in range(8):
        cos_v = _DCT_COS[v]
        for u in range(8):
            if u == 0 and v == 0:
                continue
            total = 0.0
            row = rows[u]
            for x in range(32):
                total += row[x] * cos_v[x]
            coefficients.append(total)
    median = statistics.median(coefficients)
    bits = "".join("1" if coefficient > median else "0" for coefficient in coefficients)
    return f"{int(bits, 2):016x}"


def hamming_hex(left: str, right: str) -> int:
    return (int(left, 16) ^ int(right, 16)).bit_count()


def fingerprint_video(
    path: Path,
    *,
    name: str,
    title: str,
    cover_sha256: str,
    body_text: str,
) -> VideoFingerprint:
    probe = _probe(path)
    canonical_visual = stream_sha256(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    canonical_audio = stream_sha256(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(AUDIO_RATE),
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "pipe:1",
        ]
    )
    gray_frames = _video_gray_frames(path)
    pcm = _decode_pcm(path)
    return VideoFingerprint(
        name=name,
        path=str(path),
        raw_sha256=sha256_file(path),
        raw_size_bytes=path.stat().st_size,
        duration_s=float(probe["duration_s"]),
        codec=str(probe["codec"]),
        width=int(probe["width"]),
        height=int(probe["height"]),
        frame_rate=str(probe["frame_rate"]),
        canonical_visual_sha256=canonical_visual,
        canonical_audio_sha256=canonical_audio,
        phashes=tuple(perceptual_hash(frame) for frame in gray_frames),
        luma_frames=gray_frames,
        audio_vectors=audio_feature_frames(pcm),
        title=title,
        cover_sha256=cover_sha256,
        body_text=body_text,
        body_hash=text_hash(body_text),
    )


def _aligned_pairs(
    left: tuple[bytes, ...],
    right: tuple[bytes, ...],
) -> tuple[int, tuple[tuple[bytes, bytes], ...]]:
    if len(left) > len(right):
        left, right = right, left
    if len(left) == len(right):
        return 0, tuple(zip(left, right, strict=True))
    best_offset = 0
    best_score = (-1, -1)
    best_pairs: tuple[tuple[bytes, bytes], ...] = ()
    for offset in range(len(right) - len(left) + 1):
        pairs = tuple((left[index], right[offset + index]) for index in range(len(left)))
        matched = sum(
            1
            for left_frame, right_frame in pairs
            if hamming_hex(perceptual_hash(left_frame), perceptual_hash(right_frame))
            <= VISUAL_HAMMING_MAX
        )
        hamming_sum = sum(
            hamming_hex(perceptual_hash(left_frame), perceptual_hash(right_frame))
            for left_frame, right_frame in pairs
        )
        score = (matched, -hamming_sum)
        if score > best_score:
            best_score = score
            best_offset = offset
            best_pairs = pairs
    return best_offset, best_pairs


def compare_visual(left: VideoFingerprint, right: VideoFingerprint) -> VisualComparison:
    offset, pairs = _aligned_pairs(left.luma_frames, right.luma_frames)
    hamming_values: list[int] = []
    luma_mads: list[float] = []
    matched = 0
    for left_frame, right_frame in pairs:
        left_hash = perceptual_hash(left_frame)
        right_hash = perceptual_hash(right_frame)
        distance = hamming_hex(left_hash, right_hash)
        hamming_values.append(distance)
        if distance <= VISUAL_HAMMING_MAX:
            matched += 1
        luma_mads.append(
            sum(abs(a - b) for a, b in zip(left_frame, right_frame, strict=True)) / len(left_frame)
        )
    count = len(pairs)
    return VisualComparison(
        match_ratio=matched / count if count else 0.0,
        matched_frames=matched,
        compared_frames=count,
        median_hamming=float(statistics.median(hamming_values)) if hamming_values else 64.0,
        mean_luma_mad=statistics.fmean(luma_mads) if luma_mads else 255.0,
        offset_frames=offset,
    )


def cosine_similarity(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def compare_audio(left: VideoFingerprint, right: VideoFingerprint) -> AudioComparison:
    a = left.audio_vectors
    b = right.audio_vectors
    if len(a) > len(b):
        a, b = b, a
    if not a or not b:
        return AudioComparison(0.0, 0.0, 0, 0, 0)
    best_offset = 0
    best_score: tuple[int, float] = (-1, -1.0)
    best_similarities: list[float] = []
    if len(a) == len(b):
        candidates = [(0, list(zip(a, b, strict=True)))]
    else:
        candidates = [
            (
                offset,
                list(zip(a, b[offset : offset + len(a)], strict=True)),
            )
            for offset in range(len(b) - len(a) + 1)
        ]
    for offset, frame_pairs in candidates:
        similarities = [cosine_similarity(x, y) for x, y in frame_pairs]
        matched = sum(1 for value in similarities if value >= AUDIO_FRAME_COSINE_MIN)
        score = (matched, statistics.fmean(similarities))
        if score > best_score:
            best_score = score
            best_offset = offset
            best_similarities = similarities
    matched = sum(1 for value in best_similarities if value >= AUDIO_FRAME_COSINE_MIN)
    return AudioComparison(
        mean_cosine=statistics.fmean(best_similarities) if best_similarities else 0.0,
        matched_ratio=matched / len(best_similarities) if best_similarities else 0.0,
        matched_frames=matched,
        compared_frames=len(best_similarities),
        offset_frames=best_offset,
    )


def compare_video_pair(left: VideoFingerprint, right: VideoFingerprint) -> PairSignals:
    return PairSignals(
        exact_visual=left.canonical_visual_sha256 == right.canonical_visual_sha256,
        exact_audio=left.canonical_audio_sha256 == right.canonical_audio_sha256,
        exact_body=left.body_hash == right.body_hash,
        visual=compare_visual(left, right),
        audio=compare_audio(left, right),
    )


def canonical_pixel_sha256(path: Path) -> str:
    return stream_sha256(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )


def fingerprint_image_sequence(
    paths: list[Path],
    *,
    name: str,
    body_text: str,
) -> ImageSequenceFingerprint:
    file_hashes = tuple(sha256_file(path) for path in paths)
    pixel_hashes = tuple(canonical_pixel_sha256(path) for path in paths)
    phashes = tuple(perceptual_hash(_image_gray_frame(path)) for path in paths)
    ordered = sha256_bytes("\n".join(pixel_hashes).encode("ascii"))
    unordered = sha256_bytes("\n".join(sorted(pixel_hashes)).encode("ascii"))
    return ImageSequenceFingerprint(
        name=name,
        file_sha256=file_hashes,
        pixel_sha256=pixel_hashes,
        phashes=phashes,
        ordered_pixel_hash=ordered,
        unordered_pixel_set_hash=unordered,
        body_text=body_text,
        body_hash=text_hash(body_text),
    )


def write_image_ppm(
    path: Path,
    *,
    background: tuple[int, int, int],
    accent: tuple[int, int, int],
    bars: tuple[int, ...],
) -> None:
    width = 160
    height = 90
    frame = bytearray(bytes(background) * (width * height))
    for index, row_count in enumerate(bars[:4]):
        x = 16 + index * 34
        color = accent if index % 2 == 0 else (238, 196, 74)
        for y in range(78, 78 - row_count * 7, -1):
            start = (y * width + x) * 3
            frame[start : start + 26 * 3] = bytes(color) * 26
    header = f"P6\n{width} {height}\n255\n".encode("ascii")
    path.write_bytes(header + frame)


def write_cover(path: Path, *, color: tuple[int, int, int], marker: int) -> str:
    path.write_bytes(struct.pack(">BIII", marker % 256, *color))
    return sha256_file(path)


def compare_images(
    left: ImageSequenceFingerprint,
    right: ImageSequenceFingerprint,
) -> PairSignals:
    return PairSignals(
        exact_visual=left.ordered_pixel_hash == right.ordered_pixel_hash,
        exact_audio=False,
        exact_body=left.body_hash == right.body_hash,
        visual=None,
        audio=None,
        same_image_set=left.unordered_pixel_set_hash == right.unordered_pixel_set_hash,
        ordered_image_pixels_equal=left.ordered_pixel_hash == right.ordered_pixel_hash,
    )


def meets_candidate_threshold(
    signals: PairSignals,
    thresholds: Thresholds,
) -> bool:
    if signals.visual is None or signals.audio is None:
        return False
    return (
        signals.audio.mean_cosine >= thresholds.audio_cosine_min
        and signals.audio.matched_ratio >= thresholds.audio_cosine_min
        and signals.visual.match_ratio >= thresholds.visual_match_ratio_min
        and signals.visual.median_hamming <= thresholds.visual_hamming_max
    )


def build_video_fixture(
    workspace: Path,
    *,
    theme: ThemeSpec,
    variant: str = "base",
    audio_music: bool = False,
) -> Path:
    theme_dir = workspace / theme.key
    theme_dir.mkdir(parents=True, exist_ok=True)
    visual_path = theme_dir / f"{variant}.video.mp4"
    wav_path = theme_dir / f"{variant}.wav"
    audio_path = theme_dir / f"{variant}.m4a"
    output_path = theme_dir / f"{variant}.mp4"
    encode_visual(visual_path, theme=theme, variant=variant)
    synthesize_audio(wav_path, theme=theme, music=audio_music)
    encode_audio(wav_path, audio_path)
    mux_media(visual_path, audio_path, output_path)
    return output_path


def copy_with_metadata_changes(
    source: Path,
    output: Path,
    *,
    title: str,
) -> None:
    shutil.copyfile(source, output)
    metadata = {
        "title": title,
        "platform": "synthetic-alternate",
        "note": "metadata is deliberately outside media content fingerprints",
    }
    output.with_suffix(".metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
