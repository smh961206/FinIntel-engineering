from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Decision(StrEnum):
    AUTO_REUSE = "AUTO_REUSE"
    AUDIO_REUSE_ONLY = "AUDIO_REUSE_ONLY"
    CANDIDATE_REVIEW = "CANDIDATE_REVIEW"
    CLIP_RELATION_CANDIDATE = "CLIP_RELATION_CANDIDATE"
    DISTINCT = "DISTINCT"


@dataclass(frozen=True)
class VisualComparison:
    match_ratio: float
    matched_frames: int
    compared_frames: int
    median_hamming: float
    mean_luma_mad: float
    offset_frames: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "match_ratio": round(self.match_ratio, 6),
            "matched_frames": self.matched_frames,
            "compared_frames": self.compared_frames,
            "median_hamming": round(self.median_hamming, 6),
            "mean_luma_mad": round(self.mean_luma_mad, 6),
            "offset_frames": self.offset_frames,
        }


@dataclass(frozen=True)
class AudioComparison:
    mean_cosine: float
    matched_ratio: float
    matched_frames: int
    compared_frames: int
    offset_frames: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "mean_cosine": round(self.mean_cosine, 6),
            "matched_ratio": round(self.matched_ratio, 6),
            "matched_frames": self.matched_frames,
            "compared_frames": self.compared_frames,
            "offset_frames": self.offset_frames,
        }


@dataclass(frozen=True)
class VideoFingerprint:
    name: str
    path: str
    raw_sha256: str
    raw_size_bytes: int
    duration_s: float
    codec: str
    width: int
    height: int
    frame_rate: str
    canonical_visual_sha256: str
    canonical_audio_sha256: str
    phashes: tuple[str, ...]
    luma_frames: tuple[bytes, ...]
    audio_vectors: tuple[tuple[float, ...], ...]
    title: str
    cover_sha256: str
    body_text: str
    body_hash: str

    def public_manifest(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "raw_sha256": self.raw_sha256,
            "raw_size_bytes": self.raw_size_bytes,
            "duration_s": round(self.duration_s, 6),
            "codec": self.codec,
            "width": self.width,
            "height": self.height,
            "frame_rate": self.frame_rate,
            "canonical_visual_sha256": self.canonical_visual_sha256,
            "canonical_audio_sha256": self.canonical_audio_sha256,
            "phashes": list(self.phashes),
            "title": self.title,
            "cover_sha256": self.cover_sha256,
            "body_hash": self.body_hash,
        }


@dataclass(frozen=True)
class ImageSequenceFingerprint:
    name: str
    file_sha256: tuple[str, ...]
    pixel_sha256: tuple[str, ...]
    phashes: tuple[str, ...]
    ordered_pixel_hash: str
    unordered_pixel_set_hash: str
    body_text: str
    body_hash: str

    def public_manifest(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "file_sha256": list(self.file_sha256),
            "pixel_sha256": list(self.pixel_sha256),
            "phashes": list(self.phashes),
            "ordered_pixel_hash": self.ordered_pixel_hash,
            "unordered_pixel_set_hash": self.unordered_pixel_set_hash,
            "body_hash": self.body_hash,
        }


@dataclass(frozen=True)
class PairSignals:
    exact_visual: bool
    exact_audio: bool
    exact_body: bool
    visual: VisualComparison | None
    audio: AudioComparison | None
    same_image_set: bool | None = None
    ordered_image_pixels_equal: bool | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "exact_visual": self.exact_visual,
            "exact_audio": self.exact_audio,
            "exact_body": self.exact_body,
            "visual": None if self.visual is None else self.visual.as_dict(),
            "audio": None if self.audio is None else self.audio.as_dict(),
            "same_image_set": self.same_image_set,
            "ordered_image_pixels_equal": self.ordered_image_pixels_equal,
        }


@dataclass(frozen=True)
class PairAssessment:
    pair_id: str
    label: str
    left: str
    right: str
    expected_decision: Decision
    expected_auto_merge: bool
    decision: Decision
    signals: PairSignals
    auto_merge: bool
    expected_candidate: bool
    candidate_detected: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "pair_id": self.pair_id,
            "label": self.label,
            "left": self.left,
            "right": self.right,
            "expected_decision": self.expected_decision.value,
            "observed_decision": self.decision.value,
            "expected_auto_merge": self.expected_auto_merge,
            "auto_merge": self.auto_merge,
            "expected_candidate": self.expected_candidate,
            "candidate_detected": self.candidate_detected,
            "signals": self.signals.as_dict(),
        }


@dataclass(frozen=True)
class Thresholds:
    audio_cosine_min: float
    visual_match_ratio_min: float
    visual_hamming_max: int = 8
    audio_frame_cosine_min: float = 0.90

    def as_dict(self) -> dict[str, Any]:
        return {
            "audio_cosine_min": self.audio_cosine_min,
            "visual_match_ratio_min": self.visual_match_ratio_min,
            "visual_hamming_max": self.visual_hamming_max,
            "audio_frame_cosine_min": self.audio_frame_cosine_min,
        }
