"""M1-14：从已提交的合成音频反查建单缺口，只在隔离 PG17 使用 Fake ASR。"""

import asyncio
import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import DEFAULT, patch
from uuid import UUID

import pytest
from live_fixture import create_live, synthetic
from sqlalchemy import Nullable, Text, and_, cast, select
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
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    Outbox,
    RecordingRun,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.audio_status import audio_dispatch_confirmed
from finintel.recording.dispatch import dispatch_audio
from finintel.recording.lease import PgLeaseStore
from finintel.recording.recovery import recover_page
from finintel.recording.retirement import dispatchable
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskRuntime
from finintel.runtime.task_filters import TaskFilters, scope_counts
from finintel.runtime.worker import TaskWorker
from finintel.transcription.persistence import ASRHandler, enqueue_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要独立 PG17"),
]


async def _gaps(db: AsyncSession, run_id: UUID, content: UUID) -> set[tuple[int, UUID]]:
    """仅核对本场已落库且可消费的片。已释放的 ASR 保护仍能证明此前建过单。"""
    registered = (
        select(MediaHold.id)
        .join(Task, Task.id == MediaHold.task_id)
        .where(
            MediaHold.artifact_id == MediaSegment.artifact_id,
            MediaHold.reason == "asr",
            Task.kind == "live_segment.asr",
            Task.content_id == content,
        )
        .correlate(MediaSegment)
        .exists()
    )
    query = (
        select(MediaSegment.sequence_no, MediaSegment.artifact_id)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(
            RecordingRun.id == run_id,
            dispatchable(),
            LiveSession.content_id == content,
            MediaSegment.track == "audio",
            MediaArtifact.content_id == content,
            MediaArtifact.kind == "audio",
            MediaArtifact.part_no == 1,
            MediaArtifact.released_at.is_(None),
            MediaBlob.state == "ready",
            MediaBlob.deleted_at.is_(None),
            ~registered,
        )
    )
    return {(seq, artifact) for seq, artifact in await db.execute(query)}


@dataclass(frozen=True)
class _Receipt:
    task: UUID
    idempotency_key: str
    generation: int
    outbox: UUID
    hold: UUID
    ledger: UUID | None


async def _receipts(db: AsyncSession, content: UUID) -> dict[UUID, _Receipt]:
    """从任务侧独立检查。左连接保留缺关联的任务，多次尝试或重复流水会产生重复行。"""
    rows = await db.execute(
        select(
            Task,
            Nullable(MediaHold),
            Nullable(Outbox),
            Nullable(TaskAttempt),
            Nullable(UsageReservation),
            Nullable(UsageLedger),
            Nullable(TranscriptSegment),
        )
        .select_from(Task)
        .outerjoin(MediaHold, and_(MediaHold.task_id == Task.id, MediaHold.reason == "asr"))
        .outerjoin(Outbox, Outbox.payload["task_id"].astext == cast(Task.id, Text))
        .outerjoin(TaskAttempt, TaskAttempt.task_id == Task.id)
        .outerjoin(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .outerjoin(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .outerjoin(TranscriptSegment, TranscriptSegment.artifact_id == MediaHold.artifact_id)
        .where(Task.content_id == content, Task.kind == "live_segment.asr")
    )
    result: dict[UUID, _Receipt] = {}
    for task, hold, outbox, attempt, reservation, ledger, line in rows:
        assert hold is not None
        assert hold.artifact_id not in result
        assert task.input_manifest["semantic_inputs"]["artifact_id"] == str(hold.artifact_id)
        assert outbox is not None
        assert outbox.topic == "task.dispatch"
        assert outbox.payload["dispatch_generation"] == task.dispatch_generation
        if task.state == "QUEUED":
            assert hold.released_at is None
            assert attempt is None
            assert line is None
        else:
            assert task.state == "SUCCESS"
            assert hold.released_at is not None
            assert attempt is not None
            assert reservation is not None
            assert ledger is not None
            assert line is not None
            assert attempt.state == "SUCCEEDED"
            assert reservation.state == "settled"
            assert ledger.provider == "fake"
            assert ledger.native_amount == Decimal("0.01")
            assert ledger.native_currency == "XTS"
            assert ledger.usage["real_supplier_spend"] is False
            assert task.result_manifest["ledger_id"] == str(ledger.id)
            assert task.result_manifest["segment_id"] == str(line.id)
        result[hold.artifact_id] = _Receipt(
            task=task.id,
            idempotency_key=task.idempotency_key,
            generation=task.dispatch_generation,
            outbox=outbox.id,
            hold=hold.id,
            ledger=ledger.id if ledger else None,
        )
    return result


def test_sealed_audio_without_tasks_resumes_once(tmp_path: Path) -> None:
    async def run() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            await _exercise(database, tmp_path)
        finally:
            await database.dispose()

    asyncio.run(run())


async def _exercise(database: Database, root: Path) -> None:
    creator, content, sid = await create_live(database)
    capture = await RecorderSupervisor(root, PgLeaseStore(database)).capture(
        Session(sid, datetime.now(UTC)), creator, synthetic(32, frequency=713), start_ms=0
    )
    run_id = capture.run_id
    cfg = load_runtime_config(ROOT)
    runtime = TaskRuntime(database, limits=cfg.queues.limits, config=cfg)
    providers = ProviderRegistry()
    fake = register_fake_provider(
        providers, provider=FakeProvider(FakeProviderSettings(currency="XTS"))
    )
    budgets = BudgetService(database, BudgetLimits(Decimal(100), Decimal(100), "XTS"))
    worker = TaskWorker(
        runtime, limits=cfg.queues.limits, handlers={"live_asr": ASRHandler(providers, budgets)}
    )

    async def execute(receipt: _Receipt) -> str:
        return await worker.execute(
            task_id=receipt.task, dispatch_generation=receipt.generation, worker_id="manifest-gap"
        )

    async def scan() -> None:
        # 合成模式默认扫描整个库，仅在原准入条件上追加本例 run，避免消费其他测试的输入。
        scope = and_(dispatchable(), RecordingRun.id == run_id)
        with patch("finintel.recording.recovery.dispatchable", return_value=scope):
            await recover_page(runtime, providers, root)

    with (
        patch.object(fake, "transcribe", wraps=fake.transcribe) as transcribe,
        patch("finintel.recording.dispatch.enqueue_asr", wraps=enqueue_asr) as enqueue,
    ):
        # 先在首片封存后停下，第二轮让首片正常建单，再在尾片的相同位置停下。
        enqueue.side_effect = [asyncio.CancelledError, DEFAULT, asyncio.CancelledError]
        with pytest.raises(asyncio.CancelledError):
            await scan()
        first = enqueue.await_args_list[-1].kwargs["artifact_id"]
        async with database.session() as db:
            filters = TaskFilters(live_session_id=sid, kind="live_segment.asr")
            _, count, _ = await scope_counts(db, filters.query(), filters)
            assert count == 0
            assert await _receipts(db, content) == {}
            assert await _gaps(db, run_id, content) == {(0, first)}

        with pytest.raises(asyncio.CancelledError):
            await scan()
        tail = enqueue.await_args_list[-1].kwargs["artifact_id"]
        assert tail != first
        enqueue.side_effect = None
        async with database.session() as db:
            assert await _gaps(db, run_id, content) == {(1, tail)}
            run = await db.get(RecordingRun, run_id)
            assert run is not None
            assert not audio_dispatch_confirmed(run.process_info)
            pending = await _receipts(db, content)
            assert set(pending) == {first}
            assert pending[first].ledger is None
        assert await execute(pending[first]) == "completed:SUCCESS"
        async with database.session() as db:
            assert await _gaps(db, run_id, content) == {(1, tail)}
            paid = (await _receipts(db, content))[first]
            assert paid.ledger is not None
            assert replace(paid, ledger=None) == pending[first]
        assert transcribe.await_count == 1

        await scan()
        async with database.session() as db:
            assert await _gaps(db, run_id, content) == set()
            recovered = await _receipts(db, content)
            assert set(recovered) == {first, tail}
            assert recovered[first] == paid
            assert recovered[tail].ledger is None
            run = await db.get(RecordingRun, run_id)
            assert run is not None
            assert audio_dispatch_confirmed(run.process_info)

        await scan()
        async with database.session() as db:
            assert await _receipts(db, content) == recovered
        assert await execute(recovered[tail]) == "completed:SUCCESS"
        async with database.session() as db:
            final = await _receipts(db, content)
            assert final[first] == paid
            assert final[tail].ledger is not None
            assert final[tail].ledger != paid.ledger
            assert replace(final[tail], ledger=None) == recovered[tail]

        # 终场已确认，除正常复扫外再强制走一次逐片核对，不能靠整场短路通过。
        await scan()
        assert await dispatch_audio(runtime, providers, root, run_id, missing_only=True) == []
        assert (await execute(paid)).startswith("noop:")
        async with database.session() as db:
            assert not await _gaps(db, run_id, content)
            assert await _receipts(db, content) == final
        assert [c.kwargs["artifact_id"] for c in enqueue.await_args_list] == [
            first,
            first,
            tail,
            tail,
        ]
        assert [c.args[0].audio_ref for c in transcribe.await_args_list] == [
            f"artifact:{first}",
            f"artifact:{tail}",
        ]
