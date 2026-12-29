"""M1-14 只在临时 PG17 中运行。单连接用例使用外层回滚，双连接用例仅在临时库提交合成任务。"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    BudgetPeriod,
    DomainEvent,
    Outbox,
    Task,
    TaskAttempt,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import ClaimedAttempt, ClaimRejected, TaskRuntime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="仅供隔离 PG17 验证"),
]
ROOT = Path(__file__).resolve().parents[3]
OLD = datetime(2001, 1, 1, tzinfo=UTC)
CHECKPOINT = {"workflows": {"local": {"steps": {"cut": {"offset": 42}}}}}


@asynccontextmanager
async def _scanner() -> AsyncIterator[RecoveryManager]:
    db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    config = load_runtime_config(ROOT)
    runtime = TaskRuntime(db, limits=config.queues.limits, config=config)
    app = Mock()
    try:
        async with db.engine.connect() as connection:
            await connection.begin()
            await connection.execute(text("SET LOCAL search_path=finintel,procrastinate,public"))
            db.session_factory.configure(bind=connection, join_transaction_mode="create_savepoint")
            # 只扫本用例的合成类型，不消费同库其他测试创建的任务。
            with patch("finintel.runtime.recovery.STAGES", {"fixture.dispatch": "summary"}):
                yield RecoveryManager(
                    db, runtime, ProcrastinateGateway("", app=app), dispatch_reconcile_seconds=30
                )
            app.open_async.assert_not_called()
            await connection.rollback()
    finally:
        await db.dispose()


async def _seed(db: AsyncSession, *, age: int = 0, published: bool = True) -> Task:
    task = Task(
        id=uuid4(),
        kind="fixture.dispatch",
        state="QUEUED",
        idempotency_key=str(uuid4()),
        input_manifest={"runtime_queue": "batch_analysis", "runtime_handler": "fake"},
        result_manifest=CHECKPOINT,
        dispatch_generation=1,
        available_at=OLD,
        updated_at=OLD + timedelta(seconds=age),
    )
    db.add(task)
    db.add(
        Outbox(
            topic="task.dispatch",
            dedup_key=f"{task.id}:1",
            payload={"task_id": str(task.id), "dispatch_generation": 1},
            published_at=OLD if published else None,
        )
    )
    await db.flush()
    return task


async def _job(db: AsyncSession, task_id: UUID, status: str, worker: int | None = None) -> None:
    await db.execute(
        text("""
            INSERT INTO procrastinate.procrastinate_jobs
                (queue_name, task_name, queueing_lock, status, worker_id)
            VALUES ('batch_analysis', 'finintel.runtime.execute', :key,
                    CAST(:status AS procrastinate.procrastinate_job_status), :worker)
        """),
        {"key": f"task:{task_id}:1", "status": status, "worker": worker},
    )


def test_healthy_prefix_orphan_jobs_and_late_claim() -> None:
    async def check() -> None:
        async with _scanner() as scanner:
            database = scanner.database
            async with database.session_factory.begin() as db:
                busy, dead = (
                    await db.scalars(
                        text("""
                    INSERT INTO procrastinate.procrastinate_workers(last_heartbeat)
                    VALUES (clock_timestamp()), ('2001-01-01') RETURNING id
                """)
                    )
                ).all()
                for _ in range(12):
                    await _job(db, (await _seed(db)).id, "todo")
                await _job(db, (await _seed(db)).id, "doing", busy)
                mixed = await _seed(db)
                await _job(db, mixed.id, "doing", dead)
                await _job(db, mixed.id, "todo")
                pending = await _seed(db, published=False)
                await _job(db, pending.id, "doing")
                (await _seed(db)).control = "paused"
                (await _seed(db)).control = "cancel_requested"
                (await _seed(db)).available_at = datetime(2100, 1, 1, tzinfo=UTC)
                (await _seed(db)).state = "RUNNING"
                (await _seed(db)).updated_at = (
                    await db.execute(select(func.clock_timestamp()))
                ).scalar_one()
                missing = await _seed(db, age=1)
                orphan = await _seed(db, age=2)
                stale = await _seed(db, age=3)
                await _job(db, orphan.id, "doing")
                await _job(db, stale.id, "doing", dead)
            assert await scanner.recover_lost_dispatches(limit=2, live_only=True) == 2
            assert await scanner.recover_lost_dispatches(limit=2, live_only=True) == 1
            assert await scanner.recover_lost_dispatches(limit=2, live_only=True) == 0
            async with database.session() as db:
                repaired = (
                    await db.scalars(
                        select(Task).where(
                            Task.kind == "fixture.dispatch", Task.dispatch_generation == 2
                        )
                    )
                ).all()
                assert {task.id for task in repaired} == {missing.id, orphan.id, stale.id}
                for task in repaired:
                    assert task.result_manifest == CHECKPOINT
                    assert task.available_at == OLD
                    outbox = await db.scalar(
                        select(Outbox).where(Outbox.dedup_key == f"{task.id}:2")
                    )
                    assert outbox
                    assert outbox.published_at is None
                    assert outbox.payload == {"task_id": str(task.id), "dispatch_generation": 2}
                    events = (
                        await db.scalars(
                            select(DomainEvent).where(DomainEvent.object_id == task.id)
                        )
                    ).all()
                    assert [e.payload["reason"] for e in events] == ["lost_dispatch_redispatched"]
            runtime = scanner.runtime
            late = await runtime.claim(task_id=orphan.id, dispatch_generation=1, worker_id="late")
            assert late == ClaimRejected("stale_generation")
            claim = await runtime.claim(task_id=orphan.id, dispatch_generation=2, worker_id="next")
            assert isinstance(claim, ClaimedAttempt)
            assert claim.attempt_no == 1

    asyncio.run(check())


def test_recheck_after_selection_and_atomic_rollback() -> None:
    async def check() -> None:
        async with _scanner() as scanner:
            database = scanner.database
            async with database.session_factory.begin() as db:
                restored, claimed, pending, lost = [await _seed(db) for _ in range(4)]
            original = await scanner._queued_dispatch_candidates(32, True)
            assert len(original) == 4
            async with database.session_factory.begin() as db:
                await _job(db, restored.id, "todo")
                outbox = await db.scalar(
                    select(Outbox).where(Outbox.dedup_key == f"{pending.id}:1")
                )
                assert outbox
                outbox.published_at = None
            claim = await scanner.runtime.claim(
                task_id=claimed.id, dispatch_generation=1, worker_id="busy"
            )
            assert isinstance(claim, ClaimedAttempt)
            # 模拟两个扫描器拿到同一份旧候选。事件写失败时整笔补派必须回滚。
            with patch.object(scanner, "_queued_dispatch_candidates", return_value=original):
                with (
                    patch.object(scanner.events, "append", side_effect=OSError("事件写入失败")),
                    pytest.raises(OSError, match="事件写入失败"),
                ):
                    await scanner.recover_lost_dispatches(live_only=True)
                async with database.session() as db:
                    assert (
                        await db.scalar(select(Task.dispatch_generation).where(Task.id == lost.id))
                        == 1
                    )
                    assert not await db.scalar(
                        select(Outbox.id).where(Outbox.dedup_key == f"{lost.id}:2")
                    )
                assert await scanner.recover_lost_dispatches(live_only=True) == 1
                assert await scanner.recover_lost_dispatches(live_only=True) == 0
            async with database.session() as db:
                assert (
                    await db.scalar(select(Task.dispatch_generation).where(Task.id == lost.id)) == 2
                )
                assert await db.scalar(select(Task.state).where(Task.id == claimed.id)) == "RUNNING"

    asyncio.run(check())


def test_prior_costs_and_active_attempts_do_not_block_next_page() -> None:
    async def check() -> None:
        async with _scanner() as scanner:
            database = scanner.database
            async with database.session_factory.begin() as db:
                day, month = [
                    BudgetPeriod(
                        id=uuid4(),
                        kind=kind,
                        currency="XTS",
                        limit_amount=1,
                        period_start=OLD,
                        period_end=OLD + timedelta(days=days),
                    )
                    for kind, days in (("day", 1), ("month", 31))
                ]
                db.add_all([day, month])
                for state in ("reserved", "submitted", "unknown", "settled", "current", "active"):
                    task = await _seed(db)
                    attempt = TaskAttempt(
                        id=uuid4(),
                        task_id=task.id,
                        dispatch_generation=1,
                        attempt_no=1,
                        fence=1,
                        state="RUNNING" if state == "active" else "LOST",
                        heartbeat_at=OLD,
                        lease_expires_at=OLD,
                    )
                    db.add(attempt)
                    await db.flush()
                    if state == "current":
                        continue
                    task.dispatch_generation = 2
                    db.add(
                        Outbox(
                            topic="task.dispatch",
                            dedup_key=f"{task.id}:2",
                            published_at=OLD,
                            payload={"task_id": str(task.id), "dispatch_generation": 2},
                        )
                    )
                    if state == "active":
                        continue
                    run = AgentRun(
                        id=uuid4(),
                        task_attempt_id=attempt.id,
                        agent_kind="fake",
                        model_snapshot={},
                        input_manifest={},
                        state="FAILED",
                    )
                    db.add(run)
                    await db.flush()
                    db.add(
                        UsageReservation(
                            agent_run_id=run.id,
                            request_key=str(uuid4()),
                            estimated_amount=1,
                            state=state,
                            day_budget_id=day.id,
                            month_budget_id=month.id,
                        )
                    )
                lost = await _seed(db, age=1)
            # 每页仅核两项，前四项都有费用风险，第五项必须可达。
            for expected in (0, 0, 1):
                assert await scanner.recover_lost_dispatches(limit=2, live_only=True) == expected
            async with database.session() as db:
                assert (
                    await db.scalar(select(Task.dispatch_generation).where(Task.id == lost.id)) == 2
                )
                assert not await db.scalar(
                    select(Task.id).where(
                        Task.kind == "fixture.dispatch", Task.dispatch_generation > 2
                    )
                )

    asyncio.run(check())


def test_lease_recovery_rechecks_generation_and_expiry() -> None:
    async def check() -> None:
        async with _scanner() as scanner:
            database = scanner.database
            async with database.session_factory.begin() as db:
                changed, renewed, unpaid, unknown = [await _seed(db) for _ in range(4)]
                for task in (changed, renewed, unpaid, unknown):
                    task.state = "RUNNING"
                    db.add(
                        TaskAttempt(
                            id=uuid4(),
                            task_id=task.id,
                            state="RUNNING",
                            dispatch_generation=1,
                            attempt_no=1,
                            fence=1,
                            heartbeat_at=OLD,
                            lease_expires_at=OLD,
                        )
                    )
                    await _job(db, task.id, "doing")
                unknown.result_manifest = {**CHECKPOINT, "side_effect_state": "submitted"}
            assert await scanner.recover_lost_dispatches(live_only=True) == 0
            candidates = await scanner._expired_attempt_candidates(32, live_only=True)
            assert len(candidates) == 4
            async with database.session_factory.begin() as db:
                current = await db.get(Task, changed.id)
                assert current
                current.dispatch_generation += 1
                attempt = await db.scalar(
                    select(TaskAttempt).where(TaskAttempt.task_id == renewed.id)
                )
                assert attempt
                attempt.lease_expires_at = datetime(2100, 1, 1, tzinfo=UTC)
            with patch.object(scanner, "_expired_attempt_candidates", return_value=candidates):
                assert await scanner.recover_expired_leases(live_only=True) == (2, 1, 1, 0, 0)
            assert await scanner.recover_expired_leases(live_only=True) == (0, 0, 0, 0, 0)
            async with database.session() as db:
                for task in (changed, renewed):
                    assert (
                        await db.scalar(select(Task.state).where(Task.id == task.id)) == "RUNNING"
                    )
                held = await db.get(Task, unknown.id)
                assert held
                assert held.control_reason == "unknown_external_side_effect"
                assert held.result_manifest["workflows"] == CHECKPOINT["workflows"]
                assert held.dispatch_generation == 1

    asyncio.run(check())


def test_busy_expired_lease_does_not_block_next_account() -> None:
    """两条独立连接，分别覆盖选页前及选页后发生的锁竞争。"""

    async def check() -> None:
        database = Database(
            DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"], statement_timeout_ms=2500)
        )
        config = load_runtime_config(ROOT)
        runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
        scanner = RecoveryManager(
            database, runtime, ProcrastinateGateway("", app=Mock()), dispatch_reconcile_seconds=1
        )
        kind = "fixture.locked-lease"
        try:
            async with database.session_factory.begin() as db:
                tasks = [await _seed(db) for _ in range(3)]
                for index, task in enumerate(tasks):
                    task.kind = kind
                    task.state = "RUNNING"
                    task.result_manifest = {**CHECKPOINT, "side_effect_state": "submitted"}
                    db.add(
                        TaskAttempt(
                            id=uuid4(),
                            task_id=task.id,
                            state="RUNNING",
                            dispatch_generation=1,
                            attempt_no=1,
                            fence=1,
                            heartbeat_at=OLD,
                            lease_expires_at=OLD + timedelta(seconds=index),
                        )
                    )
            with patch("finintel.runtime.recovery.STAGES", {kind: "summary"}):
                selected = await scanner._expired_attempt_candidates(3, live_only=True)
                assert [row[0] for row in selected] == [t.id for t in tasks]
                async with database.session_factory.begin() as holder:
                    assert await holder.get(Task, tasks[0].id, with_for_update=True)
                    assert await holder.get(TaskAttempt, selected[1][1], with_for_update=True)
                    # 即使前两项占满一页，也能处理后面的独立任务。
                    assert await scanner.recover_expired_leases(limit=1, live_only=True) == (
                        1,
                        0,
                        1,
                        0,
                        0,
                    )
                    with patch.object(
                        scanner, "_expired_attempt_candidates", return_value=selected
                    ):
                        assert await scanner.recover_expired_leases(live_only=True) == (
                            0,
                            0,
                            0,
                            0,
                            0,
                        )
                assert await scanner.recover_expired_leases(live_only=True) == (2, 0, 2, 0, 0)
                assert await scanner.recover_expired_leases(live_only=True) == (0, 0, 0, 0, 0)
            async with database.session() as db:
                for task in tasks:
                    current = await db.get(Task, task.id)
                    assert current
                    assert current.control_reason == "unknown_external_side_effect"
                    assert current.dispatch_generation == 1
                    assert current.result_manifest["workflows"] == CHECKPOINT["workflows"]
        finally:
            await database.dispose()

    asyncio.run(check())
