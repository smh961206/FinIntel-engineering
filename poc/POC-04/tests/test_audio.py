from __future__ import annotations

import wave
from pathlib import Path

import pytest
from finintel_poc04.audio import (
    AudioContractError,
    inspect_pcm_wav,
    write_silent_pcm_wav,
)


def test_missing_30_second_chunk_and_tail_are_valid(tmp_path: Path) -> None:
    regular = write_silent_pcm_wav(tmp_path / "regular.wav")
    tail = write_silent_pcm_wav(tmp_path / "tail.wav", duration_ms=10_000)

    assert regular.duration_ms == 30_000
    assert regular.sample_rate == 16_000
    assert regular.channels == 1
    assert regular.sample_width_bytes == 2
    assert len(regular.sha256) == 64
    assert tail.duration_ms == 10_000


def test_stereo_wav_is_allowed(tmp_path: Path) -> None:
    inspected = write_silent_pcm_wav(tmp_path / "stereo.wav", duration_ms=1_000, channels=2)

    assert inspected.channels == 2
    assert inspected.duration_ms == 1_000


def test_unsupported_sample_rate_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad-rate.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(11_025)
        audio.writeframes(b"\x00\x00" * 100)

    with pytest.raises(AudioContractError, match="sample rate"):
        inspect_pcm_wav(path)


def test_non_16_bit_and_overlong_audio_are_rejected(tmp_path: Path) -> None:
    non_pcm16 = tmp_path / "pcm8.wav"
    with wave.open(str(non_pcm16), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(1)
        audio.setframerate(16_000)
        audio.writeframes(b"\x00" * 100)
    with pytest.raises(AudioContractError, match="16-bit"):
        inspect_pcm_wav(non_pcm16)

    overlong = tmp_path / "overlong.wav"
    with wave.open(str(overlong), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8_000)
        audio.writeframes(b"\x00\x00" * (8_000 * 121))
    with pytest.raises(AudioContractError, match="120 seconds"):
        inspect_pcm_wav(overlong)
