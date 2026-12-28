"""仅使用 M004 临时 PG17 实例和本地合成 WAV。"""

import asyncio
import io
import os
import wave
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    DomainEvent,
    MediaHold,
    Outbox,
    RecordingRun,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.recording.audio import AudioSegment as Sealed
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import StaleFence
from finintel.runtime.service import ClaimedAttempt, TaskRuntime
from finintel.runtime.worker import ExecutionContext, LeaseGuard, TaskWorker
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import ASRHandler, enqueue_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("M004_APP_ASYNC_DSN"), reason="未配置临时 PG17"),
]


def fixture(run_id: UUID) -> Sealed:
    data = io.BytesIO()
    with wave.open(data, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(run_id.bytes * 2)
    return Sealed(run_id, 0, 0, 16, data.getvalue())


@pytest.mark.parametrize(
    "mode", ["success", "budget", "rate_limited", "unknown_after_send", "stale"]
)
def test_persist_asr(tmp_path: Path, mode: str) -> None:
    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            await run_case(database, tmp_path, mode)
        finally:
            await database.dispose()

    asyncio.run(scenario())


async def run_case(database: Database, root: Path, mode: str) -> None:
    _, content, session = await create_live(database)
    run_id = uuid4()
    async with database.session_factory.begin() as db:
        db.add(
            RecordingRun(
                id=run_id,
                session_id=session,
                run_no=1,
                fence=1,
                state="RECORDING",
                started_at=datetime.now(UTC),
            )
        )
    sealed = fixture(run_id)
    artifact = await seal_audio(database, root, sealed)
    audio = AudioSegment.from_wav(sealed.wav, run_id=run_id, seq=0, start_ms=0, sample_count=16)
    cfg = load_runtime_config(ROOT)
    runtime = TaskRuntime(database, limits=cfg.queues.limits, config=cfg)
    providers = ProviderRegistry()
    currency = "XAU" if mode == "budget" else "XTS"
    fault = mode if mode in {"rate_limited", "unknown_after_send"} else None
    register_fake_provider(
        providers, provider=FakeProvider(FakeProviderSettings(currency=currency, fault=fault))
    )
    limit = Decimal("0" if mode == "budget" else "100")
    budgets = BudgetService(database, BudgetLimits(limit, limit, currency))
    handler = ASRHandler(providers, budgets)
    worker = TaskWorker(runtime, limits=cfg.queues.limits, handlers={"live_asr": handler})

    async def enqueue() -> UUID:
        return (
            await enqueue_asr(runtime, providers, artifact_id=artifact, audio=audio, sequence_no=0)
        ).task.id

    task_id = await enqueue()
    assert await enqueue() == task_id
    async with database.session() as db:
        assert await db.scalar(
            select(Outbox.id).where(Outbox.payload["task_id"].astext == str(task_id))
        )
    if mode == "stale":
        claim = await runtime.claim(task_id=task_id, dispatch_generation=1, worker_id="fixture")
        assert isinstance(claim, ClaimedAttempt)
        guard = LeaseGuard(runtime, claim, heartbeat_seconds=1, lease_seconds=30)
        outcome = await handler.execute(
            ExecutionContext(claim, "live_segment.asr", claim.input_manifest, guard, runtime)
        )
        with pytest.raises(StaleFence):
            await runtime.complete_attempt(
                replace(claim, fence=claim.fence - 1),
                outcome_state=outcome.state,
                result_manifest=outcome.result_manifest,
                publish=outcome.publish,
            )

        async def interrupt(db: AsyncSession, locked: Task) -> dict[str, object]:
            assert outcome.publish is not None
            await outcome.publish(db, locked)
            await db.flush()
            raise ValueError("发布后模拟故障")

        with pytest.raises(ValueError, match="发布后模拟故障"):
            await runtime.complete_attempt(
                claim,
                outcome_state=outcome.state,
                result_manifest=outcome.result_manifest,
                publish=interrupt,
            )
        async with database.session() as db:
            assert (
                await db.scalar(select(Document.id).where(Document.content_id == content)) is None
            )
            assert (
                await db.scalar(
                    select(DomainEvent.event_id).where(
                        DomainEvent.payload["content_id"].astext == str(content)
                    )
                )
                is None
            )
            assert (
                await db.scalar(
                    select(TranscriptSegment.id).where(TranscriptSegment.content_id == content)
                )
                is None
            )
            assert await db.scalar(
                select(MediaHold.id).where(
                    MediaHold.task_id == task_id, MediaHold.released_at.is_(None)
                )
            )
        await runtime.complete_attempt(
            claim,
            outcome_state=outcome.state,
            result_manifest=outcome.result_manifest,
            publish=outcome.publish,
        )
        return
    result = await worker.execute(task_id=task_id, dispatch_generation=1, worker_id="fixture")
    task = (await runtime.get_task(task_id)).task
    expected = {
        "budget": "WAITING_BUDGET",
        "rate_limited": "RETRY_WAITING",
        "unknown_after_send": "RETRY_WAITING",
        "success": "SUCCESS",
    }
    assert task.state == expected[mode], (result, task.result_manifest)
    if mode in ("rate_limited", "unknown_after_send"):
        await _check_retry(database, runtime, budgets, task, content, mode)
        return
    async with database.session() as db:
        hold = (await db.scalars(select(MediaHold).where(MediaHold.task_id == task_id))).one()
        lines = (
            await db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.content_id == content)
            )
        ).all()
        if mode != "success":
            assert hold.released_at is None
            assert not lines
            assert not await runtime.reconciliation_required(db, task)
            return
        assert hold.released_at is not None
        assert len(lines) == 1
        line = lines[0]
        doc = await db.get(Document, line.raw_document_id)
        assert doc
        assert doc.current_version_id
        raw = await db.get(DocumentVersion, doc.current_version_id)
        assert raw
        assert raw.body == "确定性转写"
        assert raw.payload["simulated"] is True
        anchor = (
            await db.scalars(select(SourceAnchor).where(SourceAnchor.source_version_id == raw.id))
        ).one()
        assert (anchor.start_ms, anchor.end_ms, anchor.precision) == (0, 1, "SEGMENT")
        event = (
            await db.scalars(select(DomainEvent).where(DomainEvent.object_id == line.id))
        ).one()
        assert event.payload["anchor_id"] == str(anchor.id)
        entry = await db.get(UsageLedger, UUID(str(task.result_manifest["ledger_id"])))
        assert entry
        assert entry.usage["real_supplier_spend"] is False
    assert (
        await worker.execute(task_id=task_id, dispatch_generation=1, worker_id="second")
    ).startswith("noop:")


async def _check_retry(
    database: Database,
    runtime: TaskRuntime,
    budgets: BudgetService,
    task: Task,
    content: UUID,
    mode: str,
) -> None:
    limited = mode == "rate_limited"
    usage = (
        select(UsageReservation.state, UsageLedger.id)
        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(TaskAttempt.task_id == task.id)
        .order_by(TaskAttempt.attempt_no)
    )
    hold = select(MediaHold).where(MediaHold.task_id == task.id)
    lines = select(TranscriptSegment).where(TranscriptSegment.content_id == content)
    async with database.session() as db:
        assert (await db.scalars(hold)).one().released_at is None
        assert not (await db.scalars(lines)).all()
        assert tuple((await db.execute(usage)).one()) == (
            "released" if limited else "unknown",
            None,
        )
        assert task.result_manifest["failure"]["side_effect_state"] == (
            "not_sent" if limited else "unknown"
        )
        assert await runtime.reconciliation_required(db, task) == (not limited)

    # 只给调度器本例候选。真实锁、期限和核账检查不能被跳过。
    with patch.object(runtime, "_waiting_task_ids", AsyncMock(return_value=[task.id])):
        async with database.session_factory.begin() as db:
            await db.execute(
                update(Task)
                .where(Task.id == task.id)
                .values(available_at=func.clock_timestamp() + timedelta(hours=1))
            )
        assert await runtime.release_waiting_tasks() == 0
        async with database.session_factory.begin() as db:
            await db.execute(
                update(Task).where(Task.id == task.id).values(available_at=func.clock_timestamp())
            )
        assert await runtime.release_waiting_tasks() == int(limited)
        assert await runtime.release_waiting_tasks() == 0

    if not limited:
        assert (await runtime.get_task(task.id)).task.dispatch_generation == 1
        return
    providers = ProviderRegistry()
    register_fake_provider(providers, provider=FakeProvider(FakeProviderSettings(currency="XTS")))
    worker = TaskWorker(
        runtime, limits=runtime.limits, handlers={"live_asr": ASRHandler(providers, budgets)}
    )
    assert (
        await worker.execute(task_id=task.id, dispatch_generation=1, worker_id="old")
    ).startswith("noop:")
    assert (
        await worker.execute(task_id=task.id, dispatch_generation=2, worker_id="resume")
        == "completed:SUCCESS"
    )
    async with database.session() as db:
        first, second = (await db.execute(usage)).all()
        assert tuple(first) == ("released", None)
        assert second[0] == "settled"
        assert second[1] is not None
        assert (await db.scalars(hold)).one().released_at is not None
        assert (await db.scalars(lines)).one().content_id == content
