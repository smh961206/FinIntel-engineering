"""未知费用先对账，核对实物与单次重发许可后再派发。"""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_asr_persistence import fixture

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.db.models import (
    AgentRun,
    DomainEvent,
    MediaHold,
    Outbox,
    RecordingRun,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import TaskControlRevoked
from finintel.runtime.service import TaskRuntime, TaskView
from finintel.runtime.worker import TaskWorker
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import ASRHandler, enqueue_asr
from finintel.transcription.reschedule import reschedule_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_reschedule(tmp_path: Path) -> None:
    async def run() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            await _check(database, tmp_path)
        finally:
            await database.dispose()

    asyncio.run(run())


async def _check(database: Database, root: Path) -> None:
    _, _, session = await create_live(database)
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
    budgets = BudgetService(database, BudgetLimits(Decimal(100), Decimal(100), "XTS"))

    def setup(unknown: bool) -> tuple[ProviderRegistry, TaskWorker]:
        providers = ProviderRegistry()
        settings = FakeProviderSettings(
            currency="XTS", fault="unknown_after_send" if unknown else None
        )
        register_fake_provider(providers, provider=FakeProvider(settings))
        return providers, TaskWorker(
            runtime, limits=cfg.queues.limits, handlers={"live_asr": ASRHandler(providers, budgets)}
        )

    initial, failing = setup(True)
    task_id = (
        await enqueue_asr(runtime, initial, artifact_id=artifact, audio=audio, sequence_no=0)
    ).task.id
    await failing.execute(task_id=task_id, dispatch_generation=1, worker_id="first")
    task = (await runtime.get_task(task_id)).task
    assert task.state == "RETRY_WAITING"
    async with database.session() as db:
        reservation = (
            await db.scalars(
                select(UsageReservation)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .where(TaskAttempt.task_id == task_id)
            )
        ).one()
        assert reservation.state == "unknown"
    providers, worker = setup(False)

    async def resend(ledger: UUID, approve: bool = True, revision: int = task.revision) -> TaskView:
        return await reschedule_asr(
            runtime,
            providers,
            root,
            task_id=task_id,
            revision=revision,
            ledger_id=ledger,
            approve_resend=approve,
        )

    with pytest.raises(ValueError, match="对账凭据"):
        await resend(uuid4())
    proof = await budgets.reconcile_unknown(
        reservation.id,
        actual_amount=Decimal("0.01"),
        provider="fake",
        provider_request_id=str(uuid4()),
        pricing_snapshot={},
        usage={},
        simulated=True,
    )
    with pytest.raises(TaskControlRevoked):
        await runtime.retry_now(task_id)
    with pytest.raises(TaskControlRevoked):
        await runtime.request_pause(task_id, reason="测试")
    with pytest.raises(ValueError, match="对账凭据"):
        await resend(uuid4())
    with pytest.raises(ValueError, match="批准"):
        await resend(proof.id, False)
    with pytest.raises(ValueError, match="版本"):
        await resend(proof.id, revision=task.revision - 1)
    path = root / "audio" / audio.sha256[:2] / (audio.sha256 + ".wav")
    path.write_bytes(bytes(len(sealed.wav)))
    with pytest.raises(ValueError, match="摘要"):
        await resend(proof.id)
    path.write_bytes(sealed.wav)
    results = await asyncio.gather(resend(proof.id), resend(proof.id), return_exceptions=True)
    assert sum(isinstance(v, TaskView) for v in results) == 1, results
    assert sum(isinstance(v, ValueError) for v in results) == 1
    async with database.session() as db:
        assert (await db.scalars(select(Outbox.id).where(Outbox.dedup_key == f"{task_id}:2"))).one()
        assert await db.scalar(
            select(MediaHold.id).where(
                MediaHold.task_id == task_id, MediaHold.released_at.is_(None)
            )
        )
    assert (
        await worker.execute(task_id=task_id, dispatch_generation=1, worker_id="old")
    ).startswith("noop:")
    assert (
        await worker.execute(task_id=task_id, dispatch_generation=2, worker_id="new")
        == "completed:SUCCESS"
    )
    with pytest.raises(ValueError, match="待重试"):
        await resend(proof.id)
    async with database.session() as db:
        approvals = await db.scalars(
            select(DomainEvent).where(
                DomainEvent.object_id == task_id,
                DomainEvent.topic == "task.updated",
                DomainEvent.payload["reason"].astext == "asr_resend_confirmed",
            )
        )
        assert approvals.one().payload["attempt_no"] == 1
        original = await db.get(UsageLedger, proof.id)
        assert original
        assert original.native_amount == Decimal("0.01")
        assert await db.scalar(select(MediaHold.released_at).where(MediaHold.task_id == task_id))
