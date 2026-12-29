"""M1-03 合成 PCM、空识别证据与付费检查点。全程内存运行。"""

import asyncio
import io
import struct
import wave
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.budget import BudgetService
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.models import ASRResponse, ProviderUsage
from finintel.ai.providers import ProviderRegistry
from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError
from finintel.timeline import progress
from finintel.timeline.coverage import verified_empty_asr
from finintel.transcription import persistence
from finintel.transcription.audio import AudioSegment
from finintel.transcription.checkpoint import DIGEST, KEY
from finintel.transcription.quality import enhance_pcm16, measure_pcm16


def _wav(level: int) -> bytes:
    # 交替正负的合成信号没有语音内容。非零 RMS 只证明有信号。
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<hh", level, -level) * 8000)
    return stream.getvalue()


def _empty(level: int, *, gain: bool = False) -> ASRResponse:
    wav = _wav(level)
    quality = enhance_pcm16(wav)[1] if gain else measure_pcm16(wav)
    return ASRResponse(
        text="",
        duration_seconds=Decimal(1),
        provider_request_id="second" if gain else "first",
        usage=ProviderUsage(audio_seconds=Decimal(1), requests=1),
        actual_cost=Decimal("0.01"),
        cost_currency="CNY",
        audio_quality=asdict(quality)
        if gain
        else {**asdict(quality), "gain_changes_pcm": enhance_pcm16(wav)[0] != wav},
    )


@pytest.fixture
def recovered_empty() -> ASRResponse:
    return persistence._merge_empty_recovery(_empty(256), _empty(256, gain=True))


@pytest.mark.parametrize(("level", "recover"), [(0, False), (32, False), (33, True)])
def test_pcm_around_minus_60_dbfs_is_only_a_recovery_signal(level: int, recover: bool) -> None:
    response = _empty(level)
    assert response.audio_quality
    assert (response.audio_quality["rms_dbfs"] is None) == (level == 0)
    assert persistence._needs_empty_recovery(response) is recover
    assert not verified_empty_asr(response.model_dump(mode="json"), "UNKNOWN_EXTERNAL")
    assert not verified_empty_asr(response.audio_quality, "VALIDATED")


def test_zero_gain_cannot_repeat_identical_pcm_under_adr_246() -> None:
    initial = _empty(4096)
    original = _wav(4096)
    enhanced, quality = enhance_pcm16(original)
    assert not persistence._needs_empty_recovery(initial)
    assert quality.gain_db == 0
    assert enhanced == original


def test_progress_separates_adjacent_empty_results_text_and_missing_proof(
    recovered_empty: ASRResponse,
) -> None:
    def row(start: int, body: str, payload: object, state: str | None) -> tuple[object, ...]:
        return (
            start,
            start + 1000,
            "audio",
            uuid4(),
            None,
            body,
            False,
            uuid4(),
            None,
            payload,
            state,
        )

    merged = recovered_empty.model_dump(mode="json")
    rows = [
        row(0, "", _empty(0).model_dump(mode="json"), "VALIDATED"),
        row(1000, "", merged, "VALIDATED"),
        row(2000, "", merged, "UNKNOWN_EXTERNAL"),
        row(3000, "", None, None),
        # 跨片重叠的非空原稿优先，不重复累计空识别区间。
        row(1500, "合成正文", None, None),
    ]
    report = Mock()
    report.first.return_value = None
    db = AsyncMock()
    db.execute.side_effect = [rows, report]
    with (
        patch.object(progress, "current_layouts", return_value={}),
        patch.object(progress, "_summary_task", return_value=None),
        patch.object(progress, "authorized_session", return_value=None),
    ):
        view = asyncio.run(progress.read_progress(db, uuid4(), uuid4()))

    assert view.transcript_bps == 2500
    assert view.empty_asr_ms == 1500
    assert [(g.start_ms, g.end_ms) for g in view.empty_asr_ranges] == [(0, 1500)]
    assert [(g.start_ms, g.end_ms) for g in view.transcript_gaps] == [(2500, 4000)]


@pytest.mark.parametrize("missing", ["simulated", "cost", "currency", "text_attempt"])
def test_unverified_empty_never_supplies_coverage(
    recovered_empty: ASRResponse, missing: str
) -> None:
    payload = recovered_empty.model_dump(mode="json")
    if missing == "simulated":
        payload["simulated"] = True
    elif missing == "cost":
        payload["actual_cost"] = None
    elif missing == "currency":
        payload["cost_currency"] = None
    else:
        payload["attempts"][0]["outcome"] = "text"
    assert not verified_empty_asr(payload, "VALIDATED")


def _replay(response: ASRResponse, *, missing_checkpoint: bool = False) -> ExecutionOutcome:
    """模拟双次请求合并结算后、发布前失联。执行 receipt 校验，数据库和外呼用桩。"""
    session = uuid4()
    adapter = Mock(spec=DeepSeekASRProvider, rate_per_hour=Decimal("1"), price_version="v1")
    providers = Mock(spec=ProviderRegistry)
    providers.registration.return_value = Mock(
        provider=adapter,
        provider_name="deepseek",
        model_id="fixture",
        config_version="v1",
        provider_config_id=str(uuid4()),
        runtime_revision=None,
        credential_revision=None,
    )
    budgets = Mock(spec=BudgetService, account_mode=False)
    handler = persistence.ASRHandler(providers, budgets, real_sessions=(session,))
    audio = AudioSegment.from_wav(_wav(256), run_id=uuid4(), seq=0, start_ms=0, sample_count=16000)
    spec = persistence.Input(
        content_id=uuid4(),
        artifact_id=uuid4(),
        audio=audio,
        sequence_no=0,
        signature="pcm16-v1:deepseek:fixture:v1:1:v1",
    )
    inputs = spec.model_dump(mode="json")
    task = Task(id=uuid4(), dispatch_generation=2, input_manifest={"semantic_inputs": inputs})
    old = TaskAttempt(id=uuid4(), task_id=task.id, dispatch_generation=1, fence=1, state="LOST")
    current = TaskAttempt(
        id=uuid4(), task_id=task.id, dispatch_generation=2, fence=2, state="RUNNING"
    )
    run = AgentRun(
        id=uuid4(),
        task_attempt_id=old.id,
        agent_kind="asr",
        state="VALIDATED",
        finished_at=datetime.now(UTC),
        input_manifest=inputs,
        model_snapshot={"signature": spec.signature, "simulated": False},
    )
    data = {
        "task_id": str(task.id),
        "attempt_id": str(old.id),
        "run_id": str(run.id),
        "generation": 1,
        "fence": 1,
        "input_hash": canonical_sha256(task.input_manifest),
        "response": response.model_dump(mode="json"),
    }
    task.result_manifest = {} if missing_checkpoint else {KEY: data}
    ledger = UsageLedger(
        id=uuid4(),
        provider="deepseek",
        provider_request_id=response.provider_request_id,
        native_amount=response.actual_cost,
        native_currency="CNY",
        quality="reported",
        usage={
            **response.usage.model_dump(mode="json"),
            DIGEST: canonical_sha256(data),
            "simulated": False,
            "real_supplier_spend": True,
        },
    )
    db = MagicMock(spec=AsyncSession)
    db.get.side_effect = [task, current]
    db.scalar.side_effect = [session, None]
    result = Mock()
    reservation = UsageReservation(id=uuid4(), agent_run_id=run.id, state="settled")
    ledger.reservation_id = reservation.id
    result.all.return_value = [(old, run, reservation, ledger)]
    db.execute.return_value = result
    context = MagicMock(spec=ExecutionContext)
    context.manifest = task.input_manifest
    context.task_kind = "live_segment.asr"
    context.claim = Mock(task_id=task.id, attempt_id=current.id)
    context.runtime._require_attempt_authority = AsyncMock()
    context.runtime.database.session_factory.begin.return_value.__aenter__.return_value = db
    with patch.object(persistence, "_authority"):
        try:
            return asyncio.run(handler.execute(context))
        finally:
            providers.transcribe.assert_not_awaited()
            budgets.reserve.assert_not_awaited()
            budgets.settle.assert_not_awaited()


def test_paid_empty_checkpoint_never_resends(recovered_empty: ASRResponse) -> None:
    outcome = _replay(recovered_empty)
    assert outcome.state == TaskState.SUCCESS
    assert outcome.result_manifest["replayed"] is True
    assert outcome.publish is not None
    with pytest.raises(WorkerExecutionError, match="缺少唯一的已结算响应") as caught:
        _replay(recovered_empty, missing_checkpoint=True)
    assert not caught.value.retryable


def test_legacy_single_receipt_needs_no_attempts_or_pcm_metadata() -> None:
    payload = _empty(0).model_dump(mode="json", exclude={"attempts", "audio_quality"})
    assert verified_empty_asr(payload, "VALIDATED")
    assert not verified_empty_asr({**payload, "provider_request_id": None}, "VALIDATED")
    assert not verified_empty_asr({**payload, "usage": {}}, "VALIDATED")


@pytest.mark.parametrize("damage", ["absent", "truncated", "duplicate", "cost_mismatch"])
def test_two_calls_require_both_consistent_receipts(
    recovered_empty: ASRResponse, damage: str
) -> None:
    payload = recovered_empty.model_dump(mode="json")
    if damage == "absent":
        payload.pop("attempts")
    elif damage == "truncated":
        payload["attempts"].pop()
    elif damage == "duplicate":
        payload["attempts"][1] = payload["attempts"][0]
    else:
        payload["actual_cost"] = "0.01"
    assert not verified_empty_asr(payload, "VALIDATED")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("role", "initial"),
        ("preprocessing", "pcm16-v1"),
        ("provider_request_id", "other"),
        ("cost_currency", "USD"),
        ("duration_seconds", "2"),
        ("usage", {"requests": 2, "audio_seconds": "1"}),
        ("usage", {"requests": 1, "audio_seconds": "2"}),
    ],
)
def test_conflicting_gain_evidence_is_not_verified(
    recovered_empty: ASRResponse, field: str, value: object
) -> None:
    payload = recovered_empty.model_dump(mode="json")
    payload["attempts"][1][field] = value
    assert not verified_empty_asr(payload, "VALIDATED")


def test_recovery_requires_distinct_request_ids(recovered_empty: ASRResponse) -> None:
    payload = recovered_empty.model_dump(mode="json")
    payload["attempts"][0]["provider_request_id"] = payload["provider_request_id"]
    assert not verified_empty_asr(payload, "VALIDATED")


def test_single_paid_replay_does_not_infer_a_gain_attempt() -> None:
    outcome = _replay(_empty(256))
    assert outcome.result_manifest == {"replayed": True}


@pytest.mark.parametrize(
    ("text", "expected"),
    [("", "still_empty"), ("合成正文", "recovered")],
    ids=["still-empty", "recovered"],
)
def test_paid_replay_preserves_recovery_outcome(text: str, expected: str) -> None:
    second = _empty(256, gain=True).model_copy(update={"text": text})
    outcome = _replay(persistence._merge_empty_recovery(_empty(256), second))
    assert outcome.state == TaskState.SUCCESS
    assert outcome.result_manifest["replayed"] is True
    assert outcome.result_manifest.get("empty_recovery") == expected
