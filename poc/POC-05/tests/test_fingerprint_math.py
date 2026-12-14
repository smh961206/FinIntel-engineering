from __future__ import annotations

import math
from array import array
from pathlib import Path

from finintel_poc05.fingerprint import (
    AUDIO_ANALYSIS_SAMPLES,
    AUDIO_RATE,
    THEMES,
    audio_feature_frames,
    cosine_similarity,
    normalize_text,
    perceptual_hash,
    render_frame,
    text_hash,
    write_image_ppm,
)


def _gradient_frame(offset: int = 0) -> bytes:
    pixels = bytearray(32 * 32)
    for y in range(32):
        for x in range(32):
            pixels[y * 32 + x] = (3 * x + 5 * y + offset) % 256
    return bytes(pixels)


def test_text_normalization_retains_numbers_signs_and_negations() -> None:
    left = "  EPS　12.4%，非-负；not  12.4% "
    right = "eps 12.4%,非-负;not 12.4%"
    assert normalize_text(left) == "eps 12.4%,非-负;not 12.4%"
    assert text_hash(left) == text_hash(right)
    assert text_hash("revenue up 12%") != text_hash("revenue down 12%")


def test_perceptual_hash_is_deterministic_and_content_sensitive() -> None:
    frame = _gradient_frame()
    inverted = bytes(255 - value for value in frame)
    assert perceptual_hash(frame) == perceptual_hash(frame)
    assert len(perceptual_hash(frame)) == 16
    assert perceptual_hash(frame) != perceptual_hash(inverted)


def test_audio_band_feature_identifies_synthetic_tone() -> None:
    samples = array(
        "h",
        (
            int(20_000 * math.sin(2.0 * math.pi * 250 * index / AUDIO_RATE))
            for index in range(AUDIO_ANALYSIS_SAMPLES)
        ),
    )
    vectors = audio_feature_frames(samples)
    assert len(vectors) == 1
    strongest_band = max(range(len(vectors[0])), key=lambda index: vectors[0][index])
    assert strongest_band == 0
    assert cosine_similarity(vectors[0], vectors[0]) > 0.999


def test_frame_variants_are_deterministic_and_visual_changes_differ() -> None:
    base = render_frame(THEMES[0], frame_index=12, total_frames=120, variant="base")
    base_again = render_frame(THEMES[0], frame_index=12, total_frames=120, variant="base")
    chart = render_frame(THEMES[0], frame_index=12, total_frames=120, variant="chart")
    subtitle = render_frame(
        THEMES[0],
        frame_index=12,
        total_frames=120,
        variant="subtitle",
    )
    assert base == base_again
    assert base != chart
    assert base != subtitle
    assert chart != subtitle
    assert len(base) == 320 * 180 * 3


def test_ppm_writer_creates_expected_binary_header(tmp_path: Path) -> None:
    path = tmp_path / "chart.ppm"
    write_image_ppm(
        path,
        background=(10, 20, 30),
        accent=(200, 100, 50),
        bars=(4, 8, 3, 6),
    )
    payload = path.read_bytes()
    assert payload.startswith(b"P6\n160 90\n255\n")
    assert len(payload) == len(b"P6\n160 90\n255\n") + 160 * 90 * 3
