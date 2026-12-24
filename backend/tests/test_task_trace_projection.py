from decimal import Decimal

from finintel.ai.models import ASRResponse, ProviderUsage
from finintel.ai.prompt_governance import DECISION_PROTOCOL, REPAIR_PROTOCOL, TOOL_RESULT_PREFIX
from finintel.db.models import Task
from finintel.runtime.task_trace import (
    _business_role,
    _call_category,
    _prompt_snapshot,
    _source_run_ids,
    _summary_group,
    _supplier_attempts,
)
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


def test_trace_projects_exact_prompt_messages_and_ignores_unverifiable_evidence() -> None:
    projected = _prompt_snapshot(
        {
            "schema_version": "prompt-request.v1",
            "messages": [
                {"role": "system", "content": "冻结指令"},
                {"role": "user", "content": "本次样本数据"},
                {"role": "system", "content": DECISION_PROTOCOL},
                {"role": "user", "content": TOOL_RESULT_PREFIX + '{"sum":3}'},
                {"role": "assistant", "content": "上次模型输出"},
                {"role": "system", "content": REPAIR_PROTOCOL + "\n校验错误：结构无效"},
            ],
            "messages_hash": "a" * 64,
        }
    )

    assert projected is not None
    assert [item.role for item in projected.messages] == [
        "system",
        "user",
        "system",
        "user",
        "assistant",
        "system",
    ]
    assert [item.kind for item in projected.messages] == [
        "instruction",
        "input",
        "decision_protocol",
        "tool_result",
        "previous_output",
        "repair",
    ]
    assert [item.content for item in projected.messages[:2]] == ["冻结指令", "本次样本数据"]
    assert projected.messages_hash == "a" * 64
    assert _prompt_snapshot(None) is None
    assert _prompt_snapshot({"messages": "损坏"}) is None


def test_trace_groups_calls_by_effect_and_keeps_other_services_distinct() -> None:
    assert _call_category("asr") == "audio_transcription"
    assert _call_category("chat") == "model"
    assert _call_category("ocr") == "other"


def test_trace_names_only_confirmed_text_pipeline_relations() -> None:
    assert (
        _business_role(
            "live_segment.asr",
            "live_segment.asr",
            "live_segment.correct",
            "live_segment.correct",
            "downstream",
        )
        == "correction"
    )
    assert (
        _business_role(
            "live_segment.correct",
            "live_segment.correct",
            "live_segment.asr",
            "live_segment.asr",
            "upstream",
        )
        == "source_transcript"
    )
    assert (
        _business_role(
            "transcript.reading_layout",
            "transcript.reading_layout",
            "live_segment.correct",
            "live_segment.correct",
            "upstream",
        )
        == "source_corrections"
    )
    assert (
        _business_role(
            "live.topics", "live.topics", "live_segment.correct", "live_segment.correct", "upstream"
        )
        == "source_corrections"
    )
    assert (
        _business_role(
            "live_segment.correct",
            "live_segment.correct",
            "live_segment.asr",
            "live_segment.asr",
            "rerun",
        )
        is None
    )
    assert (
        _business_role(
            "live.summary", "live.summary", "live_segment.asr", "live_segment.asr", "upstream"
        )
        is None
    )


def test_trace_groups_only_pt010_tasks_by_frozen_session_and_digest() -> None:
    def task(
        *,
        kind: str = "live.summary",
        code: str = "PT-010",
        scope: str = "session",
        digest: str = "a" * 64,
    ) -> Task:
        return Task(
            kind=kind,
            state="SUCCESS",
            idempotency_key="test",
            input_manifest={
                "scope_key": scope,
                "semantic_inputs": {"code": code, "digest": digest},
            },
        )

    assert _summary_group(task()) == ("session", "a" * 64)
    assert _summary_group(task(code="PT-004")) is None
    assert _summary_group(task(kind="live.topics")) is None
    assert _summary_group(task(scope="")) is None


def test_trace_reads_only_valid_frozen_source_run_ids() -> None:
    run = "11111111-2222-4333-8444-555555555555"
    task = Task(
        kind="live.summary",
        state="SUCCESS",
        idempotency_key="test",
        result_manifest={"source_runs": [run, "invalid", 3]},
    )

    assert [str(value) for value in _source_run_ids(task)] == [run]
