"""合成 ASR 请求，不接触真实媒体、供应商、预算或数据库。"""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.budget import BudgetService
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.errors import FailureStage, ProviderCallError
from finintel.ai.models import ASRResponse
from finintel.ai.providers import ProviderRegistry
from finintel.db.models import Task, TaskAttempt
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, LeaseRevoked, WorkerExecutionError
from finintel.transcription import persistence
from finintel.transcription.audio import AudioSegment
from test_live_empty_asr_diagnostics import _empty, _replay, _wav


@pytest.mark.parametrize(
    "case",
    [
        "refused_before",
        "timeout_after",
        "recovery_refused",
        "scope_before",
        "scope_after",
        "lease_after",
        "local_revoked",
        "changed_provider",
        "media_changed",
        "missing_id",
        "duplicate_id",
        "extra_request",
        "wrong_duration",
        "recovered",
        "silent",
    ],
)
def test_gain_requires_fresh_authority_and_distinct_receipts(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = uuid4()
    adapter = Mock(spec=DeepSeekASRProvider, rate_per_hour=Decimal("1"), price_version="v1")
    adapter.estimate_asr.return_value = SimpleNamespace(
        currency="CNY", amount=Decimal("0.01"), pricing_snapshot={}
    )
    providers = Mock(spec=ProviderRegistry)
    registration = Mock(
        provider=adapter,
        provider_name="deepseek",
        model_id="fixture",
        config_version="v1",
        provider_config_id=str(uuid4()),
        runtime_revision=None,
        credential_revision=None,
    )
    providers.registration.return_value = registration
    budgets = Mock(spec=BudgetService, account_mode=True)
    budgets.limits = SimpleNamespace(currency="CNY")
    reservation = uuid4()
    budgets.reserve.return_value = SimpleNamespace(id=reservation)
    handler = persistence.ASRHandler(providers, budgets)
    level = 0 if case == "silent" else 256
    audio = AudioSegment.from_wav(
        _wav(level), run_id=uuid4(), seq=0, start_ms=0, sample_count=16000
    )
    spec = persistence.Input(
        content_id=uuid4(),
        artifact_id=uuid4(),
        audio=audio,
        sequence_no=0,
        signature="pcm16-v1:deepseek:fixture:v1:1:v1",
    )
    task = Task(
        id=uuid4(),
        input_manifest={"semantic_inputs": spec.model_dump(mode="json")},
        result_manifest={},
    )
    current = TaskAttempt(id=uuid4(), task_id=task.id, state="RUNNING")
    ctx = MagicMock(spec=ExecutionContext)
    ctx.claim = Mock(task_id=task.id, attempt_id=current.id)
    ctx.manifest = task.input_manifest
    ctx.task_kind = "live_segment.asr"
    ctx.runtime._require_attempt_authority = AsyncMock()
    ctx.runtime.record_side_effect_state = AsyncMock()
    db = MagicMock(spec=AsyncSession)
    db.get.side_effect = [task, current]
    db.scalar.side_effect = [session, None]
    ctx.runtime.database.session_factory.begin.return_value.__aenter__.return_value = db
    ctx.runtime.database.session.return_value.__aenter__.return_value = db
    valid = SimpleNamespace(valid=True)
    revoked = SimpleNamespace(valid=False, reason="stale_fence")
    ctx.runtime.heartbeat = AsyncMock(
        side_effect=[valid, revoked if case == "lease_after" else valid]
    )
    auth = AsyncMock(
        side_effect=[
            session,
            None if case == "scope_before" else session,
            None if case == "scope_after" else session,
        ]
    )
    media = AsyncMock()
    monkeypatch.setattr(persistence, "authorized_session", auth)
    monkeypatch.setattr(persistence, "_authority", media)
    monkeypatch.setattr(persistence, "receipt", AsyncMock(return_value=None))
    stage = AsyncMock(return_value="digest")
    monkeypatch.setattr(persistence, "stage", stage)

    async def respond(*args: object, **kwargs: object) -> ASRResponse:
        if case == "timeout_after":
            raise ProviderCallError(
                "TIMEOUT",
                "回执未知",
                stage=FailureStage.AFTER_SEND,
                retryable=True,
                cost_unknown=True,
            )
        if case == "refused_before" or (
            case == "recovery_refused" and providers.transcribe.await_count == 2
        ):
            raise ProviderCallError(
                "REJECTED", "明确未提交", stage=FailureStage.BEFORE_SEND, retryable=True
            )
        if providers.transcribe.await_count == 1:
            if case == "local_revoked":
                ctx.lease.check.side_effect = LeaseRevoked("control_revoked")
            if case == "changed_provider":
                providers.registration.return_value = Mock()
            if case == "media_changed":
                media.side_effect = ValueError("音频归属已变化")
            first = _empty(level)
            if case == "missing_id":
                return first.model_copy(update={"provider_request_id": " "})
            if case == "extra_request":
                return first.model_copy(
                    update={"usage": first.usage.model_copy(update={"requests": 2})}
                )
            if case == "wrong_duration":
                return first.model_copy(update={"duration_seconds": Decimal(2)})
            return first
        second = _empty(level, gain=True)
        return second.model_copy(
            update={
                "provider_request_id": " first " if case == "duplicate_id" else "second",
                "text": "合成文本",
            }
        )

    providers.transcribe.side_effect = respond
    if case in ("recovered", "silent"):
        outcome = asyncio.run(handler.execute(ctx))
        assert outcome.state == TaskState.SUCCESS
        calls = 1 if case == "silent" else 2
        assert providers.transcribe.await_count == calls
        assert ctx.runtime.heartbeat.await_count == calls
        assert auth.await_count == calls + 1
        assert stage.await_args is not None
        assert stage.await_args.args[1].usage.requests == calls
        assert budgets.settle.await_args.kwargs["actual_amount"] == Decimal("0.01") * calls
        budgets.mark_unknown.assert_not_awaited()
        return
    if case in ("lease_after", "local_revoked"):
        with pytest.raises(LeaseRevoked):
            asyncio.run(handler.execute(ctx))
    else:
        with pytest.raises(WorkerExecutionError) as error:
            asyncio.run(handler.execute(ctx))
        if case in ("scope_before", "refused_before"):
            assert error.value.side_effect_state == "not_sent"
            assert providers.transcribe.await_count == (0 if case == "scope_before" else 1)
            budgets.release_confirmed_not_sent.assert_awaited_once_with(reservation)
            budgets.mark_unknown.assert_not_awaited()
            return
        assert error.value.side_effect_state == "unknown"
        budgets.mark_unknown.assert_awaited_once_with(reservation)
    assert providers.transcribe.await_count == (
        2 if case in ("duplicate_id", "recovery_refused") else 1
    )
    budgets.release_confirmed_not_sent.assert_not_awaited()
    budgets.settle.assert_not_awaited()
    stage.assert_not_awaited()


def test_damaged_paid_checkpoint_is_never_classified_as_not_sent() -> None:
    with pytest.raises(WorkerExecutionError) as error:
        _replay(_empty(256), missing_checkpoint=True)
    assert error.value.side_effect_state == "unknown"
    assert not error.value.retryable


@pytest.mark.parametrize("damage", ["duplicate", "truncated", "price", "wrong_outcome", "clean"])
def test_replay_checks_call_evidence_even_when_ledger_digest_matches(damage: str) -> None:
    merged = persistence._merge_empty_recovery(
        _empty(256), _empty(256, gain=True).model_copy(update={"text": "原始结果"})
    )
    first, second = merged.attempts
    if damage == "duplicate":
        first = first.model_copy(update={"provider_request_id": " second "})
    elif damage == "price":
        first = first.model_copy(update={"actual_cost": Decimal("0.99")})
    elif damage == "wrong_outcome":
        second = second.model_copy(update={"outcome": "empty"})
    attempts = () if damage == "truncated" else (first, second)
    saved = merged.model_copy(update={"attempts": attempts})
    if damage == "clean":
        outcome = _replay(saved)
        assert outcome.publish is not None
        assert outcome.result_manifest == {"replayed": True, "empty_recovery": "recovered"}
        return
    with pytest.raises(WorkerExecutionError) as error:
        _replay(saved)
    assert error.value.side_effect_state == "unknown"
    assert not error.value.retryable
