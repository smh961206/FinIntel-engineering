"""真实 ASR 路由的未外发失败替代任务。使用冻结输入、内存音频和查询替身。"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from finintel.ai.budget import BudgetService
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.errors import ProviderPriceUnknown
from finintel.ai.providers import ProviderRegistry
from finintel.db.models import LiveSession, MediaArtifact, MediaBlob, MediaHold, Task, TaskAttempt
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, WorkerExecutionError
from finintel.transcription import persistence
from finintel.transcription.audio import AudioSegment
from finintel.transcription.failed_asr import _retry_draft
from test_live_empty_asr_diagnostics import _empty, _wav


@pytest.mark.parametrize(
    "case",
    [
        "approved",
        "paid_replay",
        "missing_marker",
        "missing_parent",
        "wrong_parent",
        "wrong_input",
        "wrong_key",
        "stale_claim",
        "cycle",
        "unknown",
        "pending_attempt",
        "orphan_checkpoint",
        "other_call",
        "other_reservation",
        "unrelated",
        "wrong_hold",
    ],
)
def test_failed_parent_exemption_only_for_the_verified_never_sent_source(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, content, artifact = uuid4(), uuid4(), uuid4()
    audio = AudioSegment.from_wav(_wav(256), run_id=uuid4(), seq=0, start_ms=0, sample_count=16000)
    spec = persistence.Input(
        content_id=content,
        artifact_id=artifact,
        audio=audio,
        sequence_no=0,
        signature="pcm16-v1:deepseek:fixture:v1:1:v1",
    )
    source = Task(
        id=uuid4(),
        state="FAILED",
        control="none",
        kind="live_segment.asr",
        content_id=content,
        priority=1,
        result_manifest={"failure": {"side_effect_state": "not_sent"}},
        input_manifest={
            "runtime_handler": "live_asr",
            "runtime_queue": "live",
            "scope_key": "scope",
            "node_id": "asr",
            "config_signature": spec.signature,
            "semantic_inputs": spec.model_dump(mode="json"),
        },
    )
    draft = _retry_draft(source, "offline")
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        input_manifest=draft.manifest(),
        idempotency_key=draft.idempotency_key(),
        rerun_of_task_id=source.id,
        content_id=content,
    )
    if case == "missing_marker":
        task.input_manifest.pop("failed_asr_retry")
    elif case == "missing_parent":
        task.rerun_of_task_id = None
    elif case == "wrong_parent":
        task.input_manifest["failed_asr_retry"]["source_task_id"] = str(uuid4())
    elif case == "wrong_key":
        task.idempotency_key = "other"
    elif case == "wrong_input":
        source.input_manifest["semantic_inputs"] = {
            **source.input_manifest["semantic_inputs"],
            "sequence_no": 2,
        }
    elif case == "unknown":
        source.result_manifest["failure"]["side_effect_state"] = "unknown"
    elif case == "orphan_checkpoint":
        source.result_manifest["asr_response_v1"] = {}
    ctx = MagicMock(spec=ExecutionContext)
    ctx.claim = Mock(task_id=task.id, attempt_id=uuid4())
    ctx.manifest = task.input_manifest
    if case == "stale_claim":
        ctx.manifest = {**task.input_manifest, "scope_key": "stale"}
    if case == "cycle":
        source.rerun_of_task_id = task.id
    ctx.task_kind = source.kind
    ctx.runtime._require_attempt_authority = AsyncMock()
    db = MagicMock(spec=AsyncSession)
    db.get.side_effect = [
        task,
        TaskAttempt(id=ctx.claim.attempt_id, task_id=task.id),
        LiveSession(id=session, content_id=content),
    ]
    ctx.runtime.database.session_factory.begin.return_value.__aenter__.return_value = db
    hold = MediaHold(task_id=source.id, artifact_id=uuid4() if case == "wrong_hold" else artifact)
    held = Mock()
    held.all.return_value = [
        (hold, MediaArtifact(id=hold.artifact_id), MediaBlob(state="ready"), source)
    ]
    attempts = Mock()
    attempts.all.return_value = [(source.id, "FAILED", datetime.now(UTC), "not_sent")]
    if case == "pending_attempt":
        attempts.all.return_value.append((source.id, "FAILED", datetime.now(UTC), "unknown"))
    db.execute.side_effect = [held, attempts, Mock()]
    db.scalars.side_effect = [
        [source.id] if case == "other_call" else [],
        [source.id] if case == "other_reservation" else [],
    ]
    dialect: type[Dialect] = postgresql.dialect

    async def scalar(statement: Select[tuple[object]]) -> object:
        sql = statement.compile(dialect=dialect())
        if "recording_runs" in str(sql):
            return session
        assert "finintel.tasks" in str(sql)
        excluded = [
            v for values in sql.params.values() if isinstance(values, (tuple, list)) for v in values
        ]
        if case == "unrelated":
            return uuid4()
        return None if source.id in excluded else source.id

    db.scalar.side_effect = scalar
    registry = Mock(spec=ProviderRegistry)
    adapter = Mock(spec=DeepSeekASRProvider, rate_per_hour=Decimal("1"), price_version="v1")
    adapter.estimate_asr.side_effect = ProviderPriceUnknown("离线预算等待")
    registry.registration.return_value = Mock(
        provider=adapter,
        provider_name="deepseek",
        model_id="fixture",
        config_version="v1",
        provider_config_id=str(uuid4()),
        runtime_revision=None,
        credential_revision=None,
    )
    budget = Mock(spec=BudgetService, account_mode=False)
    handler = persistence.ASRHandler(registry, budget, real_sessions=(session,))
    monkeypatch.setattr(persistence, "_authority", AsyncMock())
    replay = AsyncMock(
        return_value=(_empty(256), uuid4(), uuid4()) if case == "paid_replay" else None
    )
    monkeypatch.setattr(persistence, "receipt", replay)
    if case == "approved":
        assert asyncio.run(handler.execute(ctx)).state == TaskState.WAITING_BUDGET
        adapter.estimate_asr.assert_called_once()
    elif case == "paid_replay":
        result = asyncio.run(handler.execute(ctx))
        assert result.result_manifest["replayed"] is True
        assert result.publish is not None
        adapter.estimate_asr.assert_not_called()
    else:
        with pytest.raises(WorkerExecutionError) as err:
            asyncio.run(handler.execute(ctx))
        assert not err.value.retryable
        if case != "unrelated":
            assert err.value.code == "ASR_RETRY_SOURCE_INVALID"
            assert err.value.side_effect_state == "unknown"
        else:
            assert err.value.code == "ASR_SEQUENCE_CONFLICT"
        adapter.estimate_asr.assert_not_called()
    budget.reserve.assert_not_awaited()
    registry.transcribe.assert_not_awaited()
