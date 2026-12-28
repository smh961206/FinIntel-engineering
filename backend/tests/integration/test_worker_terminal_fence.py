"""M1-14：在临时 PG17 让迟到的模型结果实际等在失租恢复持有的行锁上。"""

import asyncio
import os
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from test_ai_runtime_integration import new_task_draft

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS, build_fake_ai_stack
from finintel.ai.models import AgentRunState
from finintel.ai.runtime import AgentRuntime
from finintel.db.models import AgentRun, DomainEvent, TaskAttempt
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.config import load_runtime_config
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import UNKNOWN_SIDE_EFFECT_REASON, ClaimedAttempt, TaskRuntime
from finintel.runtime.states import TaskState

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.getenv("M004_APP_ASYNC_DSN") and os.getenv("M004_APP_SYNC_DSN")),
        reason="需要隔离 PG17",
    ),
]


class RecoveryBarrier(DomainEventWriter):
    """恢复已 flush，尚未提交。只有指定会话在本事务后排队才放行。"""

    def __init__(self, run_id: UUID, waiter_pid: int) -> None:
        self.run_id = run_id
        self.waiter_pid = waiter_pid
        self.locked = asyncio.Event()
        self.finished_at: datetime | None = None

    async def append(
        self,
        session: AsyncSession,
        *,
        topic: EventTopic | str,
        object_id: UUID | None,
        payload: dict[str, object],
    ) -> DomainEvent:
        assert topic == EventTopic.TASK_UPDATED
        assert payload["reason"] == UNKNOWN_SIDE_EFFECT_REASON
        self.finished_at = await session.scalar(
            select(AgentRun.finished_at).where(
                AgentRun.id == self.run_id, AgentRun.state == AgentRunState.UNKNOWN_EXTERNAL
            )
        )
        assert self.finished_at is not None
        self.locked.set()
        # 查询等待方的表锁和直接阻塞者，不以协程启动或固定延时推断已发生竞争。
        blocked = text(
            "SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid)) AND EXISTS ("
            " SELECT 1 FROM pg_locks WHERE pid = :pid"
            " AND relation = 'finintel.agent_runs'::regclass"
            " AND mode = 'RowShareLock' AND granted)"
        )
        try:
            async with asyncio.timeout(5):
                while True:
                    if await session.scalar(blocked, {"pid": self.waiter_pid}):
                        break
                    await asyncio.sleep(0.01)
        except TimeoutError:
            pytest.fail(f"未观测到迟到会话 {self.waiter_pid} 在 AgentRun 行锁上等待")
        return await super().append(session, topic=topic, object_id=object_id, payload=payload)


@pytest.mark.parametrize(
    "late",
    [
        pytest.param(AgentRunState.VALIDATED, id="late-success"),
        pytest.param(AgentRunState.UNKNOWN_EXTERNAL, id="late-same-state"),
        pytest.param(None, id="normal-success"),
    ],
)
def test_worker_terminal_fence(late: AgentRunState | None) -> None:
    async def scenario() -> None:
        # 独立的单连接池，迟到方从查询 PID 到结束调用始终复用同一后端。
        settings = DatabaseSettings(
            os.environ["M004_APP_ASYNC_DSN"], pool_size=1, max_overflow=0, statement_timeout_ms=8000
        )
        database, finisher = Database(settings), Database(settings)
        try:
            async with asyncio.timeout(20):
                stack = await build_fake_ai_stack(
                    finisher, repo_root=ROOT, budget_limits=FAKE_BUDGET_LIMITS
                )
                await _exercise(database, stack.runtime, late)
        finally:
            await asyncio.gather(database.dispose(), finisher.dispose())

    asyncio.run(scenario())


async def _exercise(database: Database, agent: AgentRuntime, late: AgentRunState | None) -> None:
    config = load_runtime_config(ROOT)
    runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
    task = (await runtime.create_task(new_task_draft())).task
    claim = await runtime.claim(
        task_id=task.id, dispatch_generation=task.dispatch_generation, worker_id="original"
    )
    assert isinstance(claim, ClaimedAttempt)
    await runtime.record_side_effect_state(claim, "submitted")
    run_id = uuid4()
    async with database.session_factory.begin() as session:
        session.add(
            AgentRun(
                id=run_id,
                task_attempt_id=claim.attempt_id,
                agent_kind="PT-020",
                model_snapshot={"simulated": True},
                input_manifest={},
                state=AgentRunState.RUNNING.value,
            )
        )
        if late is not None:
            attempt = await session.get(TaskAttempt, claim.attempt_id)
            assert attempt is not None
            now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            attempt.lease_expires_at = now - timedelta(seconds=1)

    if late is None:
        await agent._finish_run(run_id, AgentRunState.VALIDATED)
        async with database.session() as session:
            completed = await session.get(AgentRun, run_id)
            assert completed is not None
            assert completed.state == AgentRunState.VALIDATED
            assert completed.finished_at is not None
        result = await runtime.complete_attempt(
            claim, outcome_state=TaskState.SUCCESS, result_manifest={"run_id": str(run_id)}
        )
        assert result.task.state == TaskState.SUCCESS
        return

    async with agent.database.session() as session:
        pid = (await session.execute(select(func.pg_backend_pid()))).scalar_one()
    barrier = RecoveryBarrier(run_id, pid)
    manager = RecoveryManager(
        database,
        runtime,
        ProcrastinateGateway(os.environ["M004_APP_SYNC_DSN"]),
        dispatch_reconcile_seconds=1,
        event_writer=barrier,
    )
    async with asyncio.TaskGroup() as group:
        recovery = group.create_task(manager.recover_expired_leases(task_id=task.id))
        await barrier.locked.wait()
        await agent._finish_run(run_id, late)

    assert recovery.result() == (1, 0, 1, 0, 0)
    # 用新会话检查双方提交后的持久化结果，包括状态相同时也不得改写的结束时间。
    async with database.session() as session:
        closed = await session.get(AgentRun, run_id)
        lost = await session.get(TaskAttempt, claim.attempt_id)
        assert closed is not None
        assert lost is not None
        assert lost.state == "LOST"
        assert closed.state == AgentRunState.UNKNOWN_EXTERNAL
        assert barrier.finished_at is not None
        assert closed.finished_at == barrier.finished_at == lost.ended_at
    current = (await runtime.get_task(task.id)).task
    assert current.state == TaskState.RETRY_WAITING
    assert current.control_reason == UNKNOWN_SIDE_EFFECT_REASON
    assert current.dispatch_generation == claim.dispatch_generation
    assert not (await runtime.heartbeat(claim)).valid


def test_summary_seal_is_atomic_and_fenced() -> None:
    from dataclasses import replace
    from datetime import UTC
    from decimal import Decimal

    from finintel.db.models import BudgetPeriod, Task, UsageLedger, UsageReservation
    from finintel.runtime.errors import InvalidTaskInput, StaleFence
    from finintel.timeline.summary_plan import SUMMARY_WORKFLOW

    async def scenario(database: Database) -> None:
        config = load_runtime_config(ROOT)
        runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
        key = "chapter_page:0"
        draft = replace(
            new_task_draft(handler="live.analysis"),
            kind="live.summary",
            semantic_inputs={
                "code": "PT-010",
                "request_key": key,
                "digest": "hash",
                "summary_stage": "chapters",
            },
        )
        task = (await runtime.create_task(draft)).task
        claim = await runtime.claim(
            task_id=task.id, dispatch_generation=task.dispatch_generation, worker_id="original"
        )
        assert isinstance(claim, ClaimedAttempt)
        await runtime.begin_workflow_step(claim, SUMMARY_WORKFLOW, key)
        run_id = uuid4()
        rid = uuid4()
        value: dict[str, object] = {
            "digest": "hash",
            "run_id": str(run_id),
            "output": {"title": "离线"},
        }
        async with database.session_factory.begin() as db:
            now = datetime.now(UTC)
            periods = [
                BudgetPeriod(
                    kind=kind,
                    period_start=now,
                    period_end=now + timedelta(days=1),
                    currency="CNY",
                    limit_amount=Decimal("1"),
                )
                for kind in ("day", "month")
            ]
            db.add_all(periods)
            db.add(
                AgentRun(
                    id=run_id,
                    task_attempt_id=claim.attempt_id,
                    agent_kind="PT-010",
                    model_snapshot={
                        "provider": "deepseek",
                        "role": "live_analysis",
                        "request_profile": "chapter_page",
                    },
                    input_manifest={},
                    state="RUNNING",
                )
            )
            await db.flush()
            db.add(
                UsageReservation(
                    id=rid,
                    agent_run_id=run_id,
                    request_key=str(uuid4()),
                    day_budget_id=periods[0].id,
                    month_budget_id=periods[1].id,
                    estimated_amount=Decimal("1"),
                    state="settled",
                )
            )

        async def seal(owner: ClaimedAttempt) -> None:
            await runtime.save_workflow_checkpoint(
                owner, SUMMARY_WORKFLOW, key, value, validated_run=(run_id, (rid,))
            )

        with pytest.raises(InvalidTaskInput):
            await seal(claim)
        async with database.session_factory.begin() as db:
            assert await db.scalar(select(AgentRun.state).where(AgentRun.id == run_id)) == "RUNNING"
            db.add(
                UsageLedger(
                    reservation_id=rid,
                    entry_key=str(uuid4()),
                    provider="deepseek",
                    native_amount=Decimal("1"),
                    native_currency="CNY",
                    budget_amount=Decimal("1"),
                    budget_currency="CNY",
                    fx_rate=Decimal("1"),
                    pricing_snapshot={},
                    quality="reported",
                    usage={
                        "simulated": False,
                        "real_supplier_spend": True,
                        "finish_reason": "stop",
                    },
                )
            )
        with pytest.raises(StaleFence):
            await seal(replace(claim, fence=claim.fence + 1))
        await seal(claim)
        with pytest.raises(InvalidTaskInput):
            await seal(claim)
        async with database.session() as db:
            assert (
                await db.scalar(select(AgentRun.state).where(AgentRun.id == run_id)) == "VALIDATED"
            )
            current = await db.get(Task, task.id)
            assert current
            state = current.result_manifest["workflows"][SUMMARY_WORKFLOW]
            assert state["steps"] == {key: value}
            assert not state["inflight"]
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(UsageLedger)
                    .where(UsageLedger.reservation_id == rid)
                )
                == 1
            )

    async def run() -> None:
        db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            await scenario(db)
        finally:
            await db.dispose()

    asyncio.run(run())


def test_diagnostics_snapshot_is_read_only() -> None:
    from finintel.runtime.live_diagnostics import snapshot

    async def run() -> None:
        db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            async with db.session() as session, session.begin():
                report = await snapshot(session, 7)
                assert report["postgres"]["capacity"] > 0
                assert await session.scalar(text("show transaction_read_only")) == "on"
        finally:
            await db.dispose()

    asyncio.run(run())


def test_publication_restarts_only_the_rolled_back_transaction() -> None:
    from finintel.db.local_retry import local_transaction
    from finintel.db.models import Task

    async def run() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            config = load_runtime_config(ROOT)
            runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
            task = (await runtime.create_task(new_task_draft())).task
            claim = await runtime.claim(
                task_id=task.id, dispatch_generation=task.dispatch_generation, worker_id="fixture"
            )
            assert isinstance(claim, ClaimedAttempt)
            invoked = 0

            async def publish(session: AsyncSession, locked: Task) -> dict[str, object]:
                nonlocal invoked
                invoked += 1
                assert not locked.result_manifest.get("discard")
                if invoked == 1:
                    locked.result_manifest = {"discard": True}
                    await session.flush()
                    await session.execute(
                        text("DO $$ BEGIN RAISE EXCEPTION USING ERRCODE='40P01'; END $$")
                    )
                return {"published": True}

            @local_transaction
            async def commit() -> None:
                await runtime.complete_attempt(
                    claim, outcome_state=TaskState.SUCCESS, publish=publish, result_manifest={}
                )

            await commit()
            saved = await runtime.get_task(task.id)
            assert saved.task.result_manifest["published"]
            assert invoked == 2
        finally:
            await database.dispose()

    asyncio.run(run())
