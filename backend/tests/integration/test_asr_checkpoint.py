"""已结算的响应只允许本地重放，模拟发布前重复失联。"""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import func, select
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
    DocumentVersion,
    MediaHold,
    RecordingRun,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import TaskControlRevoked
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import ClaimedAttempt, TaskRuntime
from finintel.runtime.worker import ExecutionContext, LeaseGuard, TaskWorker
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import ASRHandler, enqueue_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("stage", ["double", "tamper", "missing", "before_settle", "after_settle"])
def test_asr_checkpoint(tmp_path: Path, stage: str) -> None:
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
    handler = ASRHandler(providers, budgets)
    worker = TaskWorker(runtime, limits=cfg.queues.limits, handlers={"live_asr": handler})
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

    async def expire(current: ClaimedAttempt) -> None:
        async with database.session_factory.begin() as db:
            attempt = await db.get(TaskAttempt, current.attempt_id)
            assert attempt
            attempt.lease_expires_at = (
                await db.execute(select(func.clock_timestamp()))
            ).scalar_one() - timedelta(seconds=1)
        await manager.recover_expired_leases()

    guard = LeaseGuard(runtime, claim, heartbeat_seconds=1, lease_seconds=30)
    context = ExecutionContext(claim, task.kind, claim.input_manifest, guard, runtime)
    interrupted = stage in ("before_settle", "after_settle")
    if interrupted:
        # 在费用事务两侧失去租约，旧执行者来不及将运行标成已验证。
        settle = budgets.settle

        async def interrupt(*args: Any, **kwargs: Any) -> UsageLedger:
            if stage == "after_settle":
                await settle(*args, **kwargs)
            await expire(claim)
            raise asyncio.CancelledError

        with (
            patch.object(budgets, "settle", side_effect=interrupt),
            pytest.raises(asyncio.CancelledError),
        ):
            await handler.execute(context)
    else:
        outcome = await handler.execute(context)
        assert outcome.publish
    async with database.session_factory.begin() as db:
        saved = await db.get(Task, task.id)
        assert saved
        data = dict(saved.result_manifest)
        checkpoint = data.pop("asr_response_v1")
        if stage == "tamper":
            data["asr_response_v1"] = {**checkpoint, "fence": 999}
        if stage in ("tamper", "missing"):
            saved.result_manifest = data
    if not interrupted:
        await expire(claim)
    if stage not in ("double", "after_settle"):
        with pytest.raises(TaskControlRevoked):
            await runtime.retry_now(task.id)
        assert (await runtime.get_task(task.id)).task.state == "RETRY_WAITING"
        async with database.session() as db:
            assert await db.scalar(
                select(MediaHold.id).where(
                    MediaHold.task_id == task.id, MediaHold.released_at.is_(None)
                )
            )
            if stage == "before_settle":
                assert (
                    await db.scalar(
                        select(UsageReservation.state).where(
                            UsageReservation.agent_run_id == uuid.UUID(checkpoint["run_id"])
                        )
                    )
                    == "unknown"
                )
        return
    with patch.object(providers, "transcribe", side_effect=AssertionError("禁止重发")) as send:
        # 调度进程快一分钟也不应让立即入队的任务在数据库端变成未来任务。
        with patch("finintel.runtime.service.datetime") as scheduler_clock:
            scheduler_clock.now.return_value = datetime.now(UTC) + timedelta(minutes=1)
            await runtime.release_waiting_tasks()
        replay = await runtime.claim(task_id=task.id, dispatch_generation=2, worker_id="second")
        assert isinstance(replay, ClaimedAttempt)
        await expire(replay)
        await runtime.release_waiting_tasks()
        status = await worker.execute(task_id=task.id, dispatch_generation=3, worker_id="third")
        assert status == "completed:SUCCESS", (
            status,
            (await runtime.get_task(task.id)).task.result_manifest.get("failure"),
        )
        send.assert_not_called()
    final = (await runtime.get_task(task.id)).task.result_manifest
    assert final["replayed"]
    async with database.session() as db:
        raw = await db.get(DocumentVersion, uuid.UUID(final["raw_version_id"]))
        assert raw
        assert raw.payload == checkpoint["response"]
        charges = (
            await db.scalars(
                select(UsageLedger)
                .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .where(TaskAttempt.task_id == task.id)
            )
        ).one()
        assert str(charges.id) == final["ledger_id"]
        assert await db.scalar(select(MediaHold.released_at).where(MediaHold.task_id == task.id))
