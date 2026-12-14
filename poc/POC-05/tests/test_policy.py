from __future__ import annotations

from finintel_poc05.models import (
    AudioComparison,
    Decision,
    PairAssessment,
    PairSignals,
    Thresholds,
    VisualComparison,
)
from finintel_poc05.policy import (
    build_threshold_report,
    decide_images,
    decide_video,
    is_auto_merge,
    is_candidate,
    summarize_decisions,
)


def _video_signals(
    *,
    exact_audio: bool = False,
    exact_visual: bool = False,
    exact_body: bool = False,
    audio_cosine: float = 0.2,
    audio_match: float = 0.2,
    visual_match: float = 0.2,
    visual_hamming: float = 25.0,
    visual_offset: int = 0,
    audio_offset: int = 0,
) -> PairSignals:
    return PairSignals(
        exact_visual=exact_visual,
        exact_audio=exact_audio,
        exact_body=exact_body,
        visual=VisualComparison(
            match_ratio=visual_match,
            matched_frames=int(visual_match * 10),
            compared_frames=10,
            median_hamming=visual_hamming,
            mean_luma_mad=20.0,
            offset_frames=visual_offset,
        ),
        audio=AudioComparison(
            mean_cosine=audio_cosine,
            matched_ratio=audio_match,
            matched_frames=int(audio_match * 10),
            compared_frames=10,
            offset_frames=audio_offset,
        ),
    )


def _assessment(
    *,
    pair_id: str,
    label: str,
    decision: Decision,
    expected: Decision,
    expected_auto: bool,
    expected_candidate: bool,
    signals: PairSignals,
) -> PairAssessment:
    return PairAssessment(
        pair_id=pair_id,
        label=label,
        left="left",
        right="right",
        expected_decision=expected,
        expected_auto_merge=expected_auto,
        decision=decision,
        signals=signals,
        auto_merge=is_auto_merge(decision),
        expected_candidate=expected_candidate,
        candidate_detected=is_candidate(decision),
    )


def test_exact_all_modalities_is_only_automatic_path() -> None:
    exact = _video_signals(
        exact_audio=True,
        exact_visual=True,
        exact_body=True,
        audio_cosine=1.0,
        audio_match=1.0,
        visual_match=1.0,
        visual_hamming=0.0,
    )
    assert decide_video(exact) is Decision.AUTO_REUSE

    changed_body = _video_signals(
        exact_audio=True,
        exact_visual=True,
        exact_body=False,
        audio_cosine=1.0,
        audio_match=1.0,
        visual_match=1.0,
        visual_hamming=0.0,
    )
    assert decide_video(changed_body) is Decision.CANDIDATE_REVIEW


def test_exact_audio_with_visual_delta_reuses_audio_only() -> None:
    signals = _video_signals(
        exact_audio=True,
        exact_visual=False,
        exact_body=True,
        audio_cosine=1.0,
        audio_match=1.0,
        visual_match=0.3,
        visual_hamming=18.0,
    )
    assert decide_video(signals) is Decision.AUDIO_REUSE_ONLY


def test_approximate_full_match_requires_review_and_clips_are_related() -> None:
    reencoded = _video_signals(
        audio_cosine=0.95,
        audio_match=0.9,
        visual_match=0.9,
        visual_hamming=4.0,
    )
    assert decide_video(reencoded) is Decision.CANDIDATE_REVIEW

    clip = _video_signals(
        audio_cosine=0.95,
        audio_match=0.9,
        visual_match=0.9,
        visual_hamming=4.0,
        visual_offset=2,
        audio_offset=2,
    )
    assert decide_video(clip) is Decision.CLIP_RELATION_CANDIDATE


def test_different_topic_is_distinct() -> None:
    signals = _video_signals()
    assert decide_video(signals) is Decision.DISTINCT


def test_image_order_is_not_equivalent() -> None:
    same_order = PairSignals(
        exact_visual=True,
        exact_audio=False,
        exact_body=True,
        visual=None,
        audio=None,
        same_image_set=True,
        ordered_image_pixels_equal=True,
    )
    reversed_order = PairSignals(
        exact_visual=False,
        exact_audio=False,
        exact_body=True,
        visual=None,
        audio=None,
        same_image_set=True,
        ordered_image_pixels_equal=False,
    )
    assert decide_images(same_order) is Decision.AUTO_REUSE
    assert decide_images(reversed_order) is Decision.CANDIDATE_REVIEW


def test_summary_reports_zero_false_auto_and_candidate_metrics() -> None:
    exact_signals = _video_signals()
    assessments = [
        _assessment(
            pair_id="exact",
            label="exact_copy",
            decision=Decision.AUTO_REUSE,
            expected=Decision.AUTO_REUSE,
            expected_auto=True,
            expected_candidate=True,
            signals=exact_signals,
        ),
        _assessment(
            pair_id="reencode",
            label="reencoded",
            decision=Decision.CANDIDATE_REVIEW,
            expected=Decision.CANDIDATE_REVIEW,
            expected_auto=False,
            expected_candidate=True,
            signals=exact_signals,
        ),
        _assessment(
            pair_id="diff",
            label="different_topic",
            decision=Decision.DISTINCT,
            expected=Decision.DISTINCT,
            expected_auto=False,
            expected_candidate=False,
            signals=exact_signals,
        ),
    ]
    summary = summarize_decisions(assessments)
    assert summary["auto_merge"] == {
        "expected": 1,
        "predicted": 1,
        "true_positive": 1,
        "false_positive": 0,
        "precision": 1.0,
        "recall": 1.0,
    }
    assert summary["full_duplicate_candidate"]["precision"] == 1.0
    assert summary["full_duplicate_candidate"]["recall"] == 1.0
    assert not summary["decision_mismatches"]


def test_threshold_report_is_observation_only() -> None:
    assessment = _assessment(
        pair_id="reencode",
        label="reencoded",
        decision=Decision.CANDIDATE_REVIEW,
        expected=Decision.CANDIDATE_REVIEW,
        expected_auto=False,
        expected_candidate=True,
        signals=_video_signals(
            audio_cosine=0.95,
            audio_match=0.9,
            visual_match=0.9,
            visual_hamming=4.0,
        ),
    )
    report = build_threshold_report([assessment])
    assert report["sweep"]["status"] == "observation_only_pending_human_review"
    assert report["decision"] == "No approximate threshold is approved for automatic merge."
    assert (
        Thresholds(audio_cosine_min=0.85, visual_match_ratio_min=0.8).as_dict()["audio_cosine_min"]
        == 0.85
    )
