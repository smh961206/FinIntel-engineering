"""PCM WAV contract validation shared by the live probe and isolation harness."""

from __future__ import annotations

import hashlib
import math
import wave
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_SAMPLE_RATES = frozenset({8_000, 16_000, 22_050, 24_000, 32_000, 44_100, 48_000})
MAX_ASR_SECONDS = 120
MAX_ASR_BYTES = 8 * 1024 * 1024


class AudioContractError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AudioInspection:
    path: Path
    size_bytes: int
    duration_ms: int
    sample_rate: int
    channels: int
    sample_width_bytes: int
    sha256: str

    def to_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "size_bytes": self.size_bytes,
            "duration_ms": self.duration_ms,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "sample_width_bytes": self.sample_width_bytes,
            "sha256": self.sha256,
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_pcm_wav(path: Path) -> AudioInspection:
    if not path.is_file():
        raise AudioContractError(f"audio file does not exist: {path}")
    size_bytes = path.stat().st_size
    if size_bytes > MAX_ASR_BYTES:
        raise AudioContractError(f"audio exceeds {MAX_ASR_BYTES} bytes")
    try:
        with wave.open(str(path), "rb") as audio:
            channels = audio.getnchannels()
            sample_width = audio.getsampwidth()
            sample_rate = audio.getframerate()
            frame_count = audio.getnframes()
            compression = audio.getcomptype()
    except (EOFError, wave.Error) as error:
        raise AudioContractError("file is not a decodable PCM WAV") from error
    if compression != "NONE":
        raise AudioContractError("compressed WAV is not accepted")
    if sample_width != 2:
        raise AudioContractError("ASR WAV must use 16-bit PCM")
    if channels not in {1, 2}:
        raise AudioContractError("ASR WAV must be mono or stereo")
    if sample_rate not in SUPPORTED_SAMPLE_RATES:
        raise AudioContractError(f"unsupported WAV sample rate: {sample_rate}")
    if frame_count <= 0:
        raise AudioContractError("audio must contain at least one frame")
    duration_ms = round(frame_count * 1000 / sample_rate)
    if duration_ms > MAX_ASR_SECONDS * 1000:
        raise AudioContractError("audio duration exceeds 120 seconds")
    return AudioInspection(
        path=path,
        size_bytes=size_bytes,
        duration_ms=duration_ms,
        sample_rate=sample_rate,
        channels=channels,
        sample_width_bytes=sample_width,
        sha256=sha256_file(path),
    )


def write_silent_pcm_wav(
    path: Path,
    *,
    duration_ms: int = 30_000,
    sample_rate: int = 16_000,
    channels: int = 1,
) -> AudioInspection:
    """Create a deterministic contract fixture, not speech-quality test data."""

    if duration_ms <= 0:
        raise ValueError("duration_ms must be positive")
    path.parent.mkdir(parents=True, exist_ok=True)
    frame_count = math.ceil(duration_ms * sample_rate / 1000)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        audio.writeframes(b"\x00\x00" * frame_count * channels)
    return inspect_pcm_wav(path)
