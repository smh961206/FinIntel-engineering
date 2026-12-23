from decimal import Decimal

from finintel.ai.models import ASRResponse, ProviderUsage
from finintel.runtime.task_trace import _supplier_attempts
from finintel.transcription.persistence import _merge_empty_recovery


def _response(*, request_id: str, text: str, cost: str, gain_db: float) -> ASRResponse:
    return ASRResponse(
        text=text,
        duration_seconds=Decimal("3.037"),
        provider_request_id=request_id,
        usage=ProviderUsage(audio_seconds=Decimal("3.037"), requests=1),
        actual_cost=Decimal(cost),
        cost_currency="CNY",
        audio_quality={"rms_dbfs": -36.1, "peak_dbfs": -12.2, "gain_db": gain_db},
    )


def test_trace_projects_both_supplier_attempts_without_response_details() -> None:
    merged = _merge_empty_recovery(
        _response(request_id="first", text="", cost="0.00086667", gain_db=0),
        _response(request_id="second", text="恢复文本", cost="0.00086667", gain_db=11.2),
    )

    projected = _supplier_attempts([item.model_dump(mode="json") for item in merged.attempts])

    assert [item.role for item in projected] == ["initial", "empty_recovery"]
    assert [item.preprocessing for item in projected] == ["pcm16-v1", "gain-v1"]
    assert [item.provider_request_id for item in projected] == ["first", "second"]
    assert [item.outcome for item in projected] == ["empty", "text"]
    assert [item.amount for item in projected] == ["0.00086667", "0.00086667"]
    assert [item.audio_seconds for item in projected] == ["3.037", "3.037"]
    assert all("rms_dbfs" not in item.model_dump() for item in projected)
    assert all("text" not in item.model_dump() for item in projected)


def test_trace_ignores_versions_without_supplier_evidence() -> None:
    assert _supplier_attempts(None) == ()
    assert _supplier_attempts([]) == ()
