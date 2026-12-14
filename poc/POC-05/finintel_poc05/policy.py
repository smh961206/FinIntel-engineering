from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Any

from .models import Decision, PairAssessment, PairSignals, Thresholds


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return round(numerator / denominator, 6)


def decide_video(signals: PairSignals) -> Decision:
    visual = signals.visual
    audio = signals.audio
    if visual is None or audio is None:
        raise ValueError("video decision requires audio and visual comparisons")
    if signals.exact_visual and signals.exact_audio and signals.exact_body:
        return Decision.AUTO_REUSE
    if signals.exact_audio and not signals.exact_visual:
        # Exact PCM equality is sufficient for ASR input reuse, never visual equivalence.
        return Decision.AUDIO_REUSE_ONLY
    if signals.exact_visual and signals.exact_audio and not signals.exact_body:
        return Decision.CANDIDATE_REVIEW
    if (
        audio.mean_cosine >= 0.85
        and audio.matched_ratio >= 0.65
        and visual.match_ratio >= 0.75
        and visual.median_hamming <= 10
    ):
        if visual.offset_frames > 0 or audio.offset_frames > 0:
            return Decision.CLIP_RELATION_CANDIDATE
        return Decision.CANDIDATE_REVIEW
    if signals.exact_visual and audio.mean_cosine >= 0.60:
        return Decision.CANDIDATE_REVIEW
    return Decision.DISTINCT


def decide_images(signals: PairSignals) -> Decision:
    if signals.ordered_image_pixels_equal and signals.exact_body:
        return Decision.AUTO_REUSE
    if signals.ordered_image_pixels_equal or signals.same_image_set:
        return Decision.CANDIDATE_REVIEW
    return Decision.DISTINCT


def is_auto_merge(decision: Decision) -> bool:
    return decision is Decision.AUTO_REUSE


def is_candidate(decision: Decision) -> bool:
    return decision in {
        Decision.AUTO_REUSE,
        Decision.CANDIDATE_REVIEW,
        Decision.CLIP_RELATION_CANDIDATE,
    }


def summarize_decisions(assessments: list[PairAssessment]) -> dict[str, Any]:
    auto_expected = sum(1 for item in assessments if item.expected_auto_merge)
    auto_predicted = sum(1 for item in assessments if item.auto_merge)
    auto_true_positive = sum(
        1 for item in assessments if item.auto_merge and item.expected_auto_merge
    )
    auto_false_positive = sum(
        1 for item in assessments if item.auto_merge and not item.expected_auto_merge
    )
    candidate_expected = sum(1 for item in assessments if item.expected_candidate)
    candidate_true_positive = sum(
        1 for item in assessments if item.expected_candidate and item.candidate_detected
    )
    candidate_false_positive = sum(
        1 for item in assessments if not item.expected_candidate and item.candidate_detected
    )
    return {
        "pair_count": len(assessments),
        "auto_merge": {
            "expected": auto_expected,
            "predicted": auto_predicted,
            "true_positive": auto_true_positive,
            "false_positive": auto_false_positive,
            "precision": _ratio(auto_true_positive, auto_predicted),
            "recall": _ratio(auto_true_positive, auto_expected),
        },
        "full_duplicate_candidate": {
            "expected": candidate_expected,
            "true_positive": candidate_true_positive,
            "false_positive": candidate_false_positive,
            "precision": _ratio(
                candidate_true_positive,
                candidate_true_positive + candidate_false_positive,
            ),
            "recall": _ratio(candidate_true_positive, candidate_expected),
        },
        "decision_mismatches": [
            {
                "pair_id": item.pair_id,
                "label": item.label,
                "expected": item.expected_decision.value,
                "observed": item.decision.value,
            }
            for item in assessments
            if item.decision is not item.expected_decision
        ],
    }


def _signal_distributions(assessments: list[PairAssessment]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[PairAssessment]] = defaultdict(list)
    for item in assessments:
        if item.signals.audio is not None and item.signals.visual is not None:
            grouped[item.label].append(item)
    output: dict[str, dict[str, Any]] = {}
    for label, items in sorted(grouped.items()):
        audio_cosines = [item.signals.audio.mean_cosine for item in items if item.signals.audio]
        audio_matched = [item.signals.audio.matched_ratio for item in items if item.signals.audio]
        visual_match = [item.signals.visual.match_ratio for item in items if item.signals.visual]
        hamming = [item.signals.visual.median_hamming for item in items if item.signals.visual]
        output[label] = {
            "count": len(items),
            "audio_mean_cosine": {
                "min": round(min(audio_cosines), 6),
                "median": round(statistics.median(audio_cosines), 6),
                "max": round(max(audio_cosines), 6),
            },
            "audio_match_ratio": {
                "min": round(min(audio_matched), 6),
                "median": round(statistics.median(audio_matched), 6),
                "max": round(max(audio_matched), 6),
            },
            "visual_match_ratio": {
                "min": round(min(visual_match), 6),
                "median": round(statistics.median(visual_match), 6),
                "max": round(max(visual_match), 6),
            },
            "visual_median_hamming": {
                "min": round(min(hamming), 6),
                "median": round(statistics.median(hamming), 6),
                "max": round(max(hamming), 6),
            },
        }
    return output


def threshold_sweep(assessments: list[PairAssessment]) -> dict[str, Any]:
    video_items = [
        item
        for item in assessments
        if item.signals.audio is not None and item.signals.visual is not None
    ]
    positive_labels = {"reencoded", "clip"}
    negative_labels = {"bgm_added", "chart_added", "different_topic", "subtitle_added"}
    negatives = [item for item in video_items if item.label in negative_labels]
    positives = [item for item in video_items if item.label in positive_labels]
    grid: list[dict[str, Any]] = []
    for audio_threshold in (0.70, 0.80, 0.85, 0.90, 0.95):
        for visual_threshold in (0.50, 0.60, 0.70, 0.80, 0.90):
            thresholds = Thresholds(
                audio_cosine_min=audio_threshold,
                visual_match_ratio_min=visual_threshold,
            )
            true_positive = sum(
                1 for item in positives if _meets_threshold(item.signals, thresholds)
            )
            false_positives = [
                item for item in negatives if _meets_threshold(item.signals, thresholds)
            ]
            grid.append(
                {
                    **thresholds.as_dict(),
                    "positive_count": len(positives),
                    "true_positive": true_positive,
                    "false_positive": len(false_positives),
                    "false_positive_labels": [item.label for item in false_positives],
                    "precision": _ratio(true_positive, true_positive + len(false_positives)),
                    "recall": _ratio(true_positive, len(positives)),
                }
            )
    return {
        "status": "observation_only_pending_human_review",
        "positive_labels": sorted(positive_labels),
        "negative_labels": sorted(negative_labels),
        "auto_path_excluded_labels": ["exact_copy", "image_pixel_reencode"],
        "grid": grid,
    }


def _meets_threshold(signals: PairSignals, thresholds: Thresholds) -> bool:
    if signals.visual is None or signals.audio is None:
        return False
    return (
        signals.audio.mean_cosine >= thresholds.audio_cosine_min
        and signals.audio.matched_ratio >= thresholds.audio_frame_cosine_min
        and signals.visual.match_ratio >= thresholds.visual_match_ratio_min
        and signals.visual.median_hamming <= thresholds.visual_hamming_max
    )


def build_threshold_report(assessments: list[PairAssessment]) -> dict[str, Any]:
    return {
        "observations": _signal_distributions(assessments),
        "sweep": threshold_sweep(assessments),
        "decision": "No approximate threshold is approved for automatic merge.",
    }
