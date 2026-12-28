"""在任务领取、预算预留及提交三个位置模拟进程丢失。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_cli import inspect_live
from live_fixture import create_live
from sqlalchemy import func, select
from test_asr_persistence import fixture

from finintel.ai.budget import BudgetLimits, BudgetReservation, BudgetService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.db.models import (
    AgentRun,
    AuditLog,
    MediaHold,
    RecordingRun,
    TaskAttempt,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import StaleDispatchGeneration, TaskControlRevoked
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import ClaimedAttempt, TaskRuntime
from finintel.runtime.worker import TaskWorker
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import ASRHandler, enqueue_asr
from finintel.transcription.reschedule import reschedule_asr
from finintel.transcription.resend import has_resend_approval

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


async def _check_review_cli(task_id: UUID, attempt_id: UUID, reservation_id: UUID) -> None:
    page = await inspect_live("review_asr", 1, "--limit", "100")
    assert set(page) == {"items", "next_cursor"}
    assert all(set(item) == {"task_id", "state", "issues"} for item in page["items"])
    record = next(item for item in page["items"] if item["task_id"] == str(task_id))
    assert record["state"] == "RETRY_WAITING"
    assert "UNKNOWN_COST" in record["issues"]
    detail = await inspect_live("review_asr", 1, "--task-id", str(task_id))
    assert detail["task_id"] == str(task_id)
    assert detail["issues"] == record["issues"]
    (attempt,) = detail["attempts"]
    assert attempt["attempt_id"] == str(attempt_id)
    assert attempt["reservation_id"] == str(reservation_id)
    assert attempt["state"] == "LOST"
    assert detail["holds"]
    assert detail["resend_ledger_id"] is None
    assert attempt["reservation_state"] == "unknown"


@pytest.mark.parametrize("stage", ["claimed", "reserved", "submitted", "settled"])
def test_lost_attempt(tmp_path: Path, stage: str) -> None:
    async def run() -> None:
        db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            await _check(db, tmp_path, stage)
        finally:
            await db.dispose()

    asyncio.run(run())


async def _check(database: Database, root: Path, stage: str) -> None:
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
    providers = ProviderRegistry()
    register_fake_provider(providers, provider=FakeProvider(FakeProviderSettings(currency="XTS")))
    worker = TaskWorker(
        runtime, limits=cfg.queues.limits, handlers={"live_asr": ASRHandler(providers, budgets)}
    )
    manager = RecoveryManager(
        database,
        runtime,
        ProcrastinateGateway(os.environ["M004_APP_SYNC_DSN"]),
        dispatch_reconcile_seconds=1,
    )
    task = (
        await enqueue_asr(runtime, providers, artifact_id=artifact, audio=audio, sequence_no=0)
    ).task
    claim = await runtime.claim(task_id=task.id, dispatch_generation=1, worker_id="lost")
    assert isinstance(claim, ClaimedAttempt)
    reservation = None
    if stage != "claimed":
        spec = task.input_manifest["semantic_inputs"]
        async with database.session_factory.begin() as db:
            run = AgentRun(
                id=uuid4(),
                task_attempt_id=claim.attempt_id,
                agent_kind="asr",
                model_snapshot={"signature": spec["signature"], "simulated": True},
                input_manifest=spec,
                state="RUNNING",
            )
            db.add(run)
        pending = await budgets.reserve(
            request_key=f"asr:{claim.attempt_id}:lost", amount=Decimal("0.01"), agent_run_id=run.id
        )
        assert isinstance(pending, BudgetReservation)
        reservation = pending
        await runtime.record_side_effect_state(claim, "submitted")
        if stage in {"submitted", "settled"}:
            await budgets.mark_submitted(reservation.id)
        if stage == "settled":
            await budgets.settle(
                reservation.id,
                actual_amount=Decimal("0.01"),
                provider="fake",
                provider_request_id=str(uuid4()),
                pricing_snapshot={},
                usage={},
                simulated=True,
            )
    async with database.session_factory.begin() as db:
        attempt = await db.get(TaskAttempt, claim.attempt_id)
        assert attempt
        attempt.lease_expires_at = (
            await db.execute(select(func.clock_timestamp()))
        ).scalar_one() - timedelta(seconds=1)
    await asyncio.gather(manager.recover_expired_leases(), manager.recover_expired_leases())
    assert not (await runtime.heartbeat(claim)).valid
    lost = (await runtime.get_task(task.id)).task
    assert lost.state == "RETRY_WAITING"
    async with database.session() as db:
        old = await db.get(TaskAttempt, claim.attempt_id)
        assert old
        assert old.state == "LOST"
        assert await db.scalar(
            select(MediaHold.id).where(
                MediaHold.task_id == task.id, MediaHold.released_at.is_(None)
            )
        )
        if reservation:
            state = await db.scalar(
                select(UsageReservation.state).where(UsageReservation.id == reservation.id)
            )
            assert (
                state
                == {"submitted": "unknown", "reserved": "released", "settled": "settled"}[stage]
            )
    if stage == "settled":
        with pytest.raises(TaskControlRevoked):
            await runtime.retry_now(task.id)
        assert (
            await worker.execute(task_id=task.id, dispatch_generation=1, worker_id="stale")
            == "noop:state_retry_waiting"
        )
        return
    if stage == "submitted":
        assert reservation
        await _check_review_cli(task.id, claim.attempt_id, reservation.id)
        with pytest.raises(TaskControlRevoked):
            await runtime.retry_now(task.id)
        ledger = await budgets.reconcile_unknown(
            reservation.id,
            actual_amount=Decimal("0.01"),
            provider="fake",
            provider_request_id=str(uuid4()),
            pricing_snapshot={},
            usage={},
            simulated=True,
        )
        with pytest.raises(TaskControlRevoked):
            await runtime.retry_now(task.id)
        reconciled = await inspect_live("review_asr", 1, "--task-id", str(task.id))
        assert "UNKNOWN_COST" not in reconciled["issues"]
        assert "RESEND_REVIEW" in reconciled["issues"]
        assert reconciled["resend_ledger_id"] is None
        (evidence,) = reconciled["attempts"]
        assert evidence["attempt_id"] == str(claim.attempt_id)
        assert evidence["reservation_id"] == str(reservation.id)
        assert evidence["reservation_state"] == "settled"
        assert evidence["ledger_id"] == str(ledger.id)
        assert evidence["ledger_quality"] == "reconciled"
        await reschedule_asr(
            runtime,
            providers,
            root,
            task_id=task.id,
            revision=lost.revision,
            ledger_id=ledger.id,
            approve_resend=True,
        )
        approved = await inspect_live("review_asr", 0, "--task-id", str(task.id))
        assert approved["resend_ledger_id"] == str(ledger.id)
        assert approved["attempts"] == reconciled["attempts"]
        assert approved["holds"] == reconciled["holds"]
    else:
        await runtime.release_waiting_tasks()
    with pytest.raises(StaleDispatchGeneration):
        await runtime.record_side_effect_state(claim, "submitted")
    assert (
        await worker.execute(task_id=task.id, dispatch_generation=2, worker_id="new")
        == "completed:SUCCESS"
    )
    if stage == "submitted":
        done = await inspect_live("review_asr", 0, "--task-id", str(task.id))
        assert done["resend_ledger_id"] is None
        old_attempt, new_attempt = done["attempts"]
        assert old_attempt == evidence
        assert new_attempt["ledger_id"] != old_attempt["ledger_id"]
        assert new_attempt["ledger_quality"] == "reported"
        assert done["holds"][0]["released"]
    async with database.session() as db:
        fences = await db.scalars(
            select(TaskAttempt.fence)
            .where(TaskAttempt.task_id == task.id)
            .order_by(TaskAttempt.attempt_no)
        )
        first, second = fences
        assert first == claim.fence
        assert second > first
        assert await db.scalar(select(MediaHold.released_at).where(MediaHold.task_id == task.id))


def test_manual_retry_requires_text_evidence_on_same_task_and_ledger() -> None:
    async def run() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            async with database.session() as db:
                cases: tuple[object, ...] = (
                    None,
                    123,
                    ["核对"],
                    {},
                    "",
                    " \t\n",
                    "　",
                    "已核对原账单",
                )
                for evidence in cases:
                    task_id, ledger_id = uuid4(), uuid4()
                    db.add(
                        AuditLog(
                            actor="operator",
                            operation="live.retry_approved",
                            object_id=task_id,
                            changes={"ledger_id": str(ledger_id), "evidence": evidence},
                        )
                    )
                    await db.flush()
                    approved = await has_resend_approval(db, task_id, ledger_id)
                    assert approved is (isinstance(evidence, str) and bool(evidence.strip()))
                    assert not await has_resend_approval(db, uuid4(), ledger_id)
                    assert not await has_resend_approval(db, task_id, uuid4())
        finally:
            await database.dispose()

    asyncio.run(run())
