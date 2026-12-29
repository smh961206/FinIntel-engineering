from decimal import Decimal

from finintel.ai.models import ASRResponse, ProviderUsage
from finintel.runtime.states import TaskState
from finintel.timeline.coverage import _verified_no_speech
from finintel.transcription.persistence import (
    _empty_recovery_outcome,
    _merge_empty_recovery,
    _needs_empty_recovery,
)


def _response(
    text: str,
    *,
    request_id: str,
    cost: str,
    rms: float | None,
    gain_db: float = 0,
) -> ASRResponse:
    return ASRResponse(
        text=text,
        duration_seconds=Decimal("2"),
        provider_request_id=request_id,
        usage=ProviderUsage(audio_seconds=Decimal("2"), requests=1),
        actual_cost=Decimal(cost),
        cost_currency="CNY",
        audio_quality={
            "rms_dbfs": rms,
            "peak_dbfs": rms,
            "gain_db": gain_db,
            "gain_changes_pcm": True,
        },
    )


def test_only_non_silent_empty_response_requests_one_recovery() -> None:
    low_signal = _response("", request_id="first", cost="0.01", rms=-41.9)
    digital_silence = _response("", request_id="silent", cost="0.01", rms=None)
    quiet_noise = _response("", request_id="quiet", cost="0.01", rms=-60.1)
    recognized = _response("已识别", request_id="text", cost="0.01", rms=-30)

    assert _needs_empty_recovery(low_signal)
    assert not _needs_empty_recovery(digital_silence)
    assert not _needs_empty_recovery(quiet_noise)
    assert not _needs_empty_recovery(recognized)
    for marker in (None, 1, "true", False):
        evidence: dict[str, object] = {"rms_dbfs": -41.9}
        if marker is not None:
            evidence["gain_changes_pcm"] = marker
        assert not _needs_empty_recovery(low_signal.model_copy(update={"audio_quality": evidence}))


def test_empty_recovery_keeps_both_requests_and_sums_usage_and_cost() -> None:
    initial = _response("", request_id="first", cost="0.01", rms=-41.9)
    recovered = _response("恢复的文本", request_id="second", cost="0.02", rms=-41.9, gain_db=12)

    merged = _merge_empty_recovery(initial, recovered)

    assert merged.text == "恢复的文本"
    assert merged.provider_request_id == "second"
    assert merged.actual_cost == Decimal("0.03")
    assert merged.usage.requests == 2
    assert merged.usage.audio_seconds == Decimal("4")
    assert merged.duration_seconds == Decimal("2")
    assert [item.role for item in merged.attempts] == ["initial", "empty_recovery"]
    assert [item.preprocessing for item in merged.attempts] == ["pcm16-v1", "gain-v1"]
    assert [item.outcome for item in merged.attempts] == ["empty", "text"]
    assert [item.provider_request_id for item in merged.attempts] == ["first", "second"]


def test_semantically_empty_recovery_is_completed_with_both_evidences() -> None:
    initial = _response("", request_id="first", cost="0.01", rms=-35)
    recovered = _response("  ", request_id="second", cost="0.02", rms=-35, gain_db=3)

    merged = _merge_empty_recovery(initial, recovered)

    assert merged.text.strip() == ""
    assert merged.usage.requests == 2
    assert [item.outcome for item in merged.attempts] == ["empty", "empty"]
    assert _empty_recovery_outcome(merged.text) == (
        TaskState.SUCCESS,
        {"empty_recovery": "still_empty"},
    )
    assert _empty_recovery_outcome("恢复成功") == (
        TaskState.SUCCESS,
        {"empty_recovery": "recovered"},
    )


def test_only_a_settled_single_empty_response_proves_no_speech() -> None:
    quiet = _response("", request_id="quiet", cost="0.01", rms=-60.1)
    recovered_empty = _merge_empty_recovery(
        _response("", request_id="first", cost="0.01", rms=-41.9),
        _response(" ", request_id="second", cost="0.02", rms=-35, gain_db=12),
    )

    assert _verified_no_speech(quiet, "VALIDATED")
    assert not _verified_no_speech(quiet, "UNKNOWN_EXTERNAL")
    assert _verified_no_speech(recovered_empty, "VALIDATED")
    assert not _verified_no_speech(
        _response("有文字", request_id="x", cost="0.01", rms=-30), "VALIDATED"
    )
