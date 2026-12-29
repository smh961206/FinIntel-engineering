"""M1-14 隔离 PG17 快测，仅用已迁移的空闲临时库，无 Worker 或真实外呼。

在 backend 下运行 python -m pytest -q -s -m integration tests/integration/test_worker_catchup_pg.py
可查看首页和续页的 EXPLAIN，复核时间游标、博主分组及排序。计划和耗时不作断言。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select, text

from finintel.db.models import Content, Creator, Outbox, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.config import load_runtime_config
from finintel.runtime.worker_catchup import SchedulerRuntime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要隔离的临时 PG17"),
]


def _runtime(database: Database) -> SchedulerRuntime:
    config = load_runtime_config()
    return SchedulerRuntime(database, limits=config.queues.limits, config=config)


@asynccontextmanager
async def _isolated_database(*, window_seconds: int = 15) -> AsyncIterator[Database]:
    settings = DatabaseSettings(
        os.environ["M004_APP_ASYNC_DSN"], statement_timeout_ms=5000, pool_timeout_seconds=3
    )
    database = Database(settings)
    try:
        async with asyncio.timeout(window_seconds):
            # 正式候选查询覆盖全表。不能顺手释放其他用例遗留的到期待办。
            if await _runtime(database)._waiting_task_ids(limit=1):
                pytest.skip("请在无其他到期待办的独立临时库运行本模块")
            yield database
    finally:
        await database.dispose()


def _pending(at: datetime, content: UUID | None = None, priority: int = 0) -> Task:
    key = uuid4()
    return Task(
        id=key,
        kind="runtime.fake",
        state="PENDING",
        available_at=at,
        priority=priority,
        content_id=content,
        idempotency_key=f"catchup-pg:{key}",
        input_manifest={"runtime_queue": "batch_analysis", "runtime_handler": "fake"},
    )


def test_due_pages_rotate_creators_and_restart_revisits_oldest() -> None:
    asyncio.run(_pages())


async def _pages() -> None:
    async with _isolated_database() as database, database.engine.connect() as connection:
        # 固定在同一外层事务内。生产 UnitOfWork 各用独立保存点，退出连接时整批回滚。
        await connection.begin()
        database.session_factory.configure(
            bind=connection, join_transaction_mode="create_savepoint"
        )
        creators = [Creator(id=uuid4(), name=f"合成博主{i}") for i in range(3)]
        contents = [
            Content(
                id=uuid4(), creator_id=creator.id, kind="video", title="合成内容", state="active"
            )
            for creator in [*creators, creators[0]]
        ]
        a, b, c, other_a = (content.id for content in contents)
        at = datetime(2020, 1, 1, tzinfo=UTC)
        # 101 条同一时间到期，确保续页依赖 UUID 次序。甲的两份内容都比乙丙更新。
        old = [_pending(at, a) for _ in range(101)]
        sparse = [_pending(at + timedelta(seconds=1), owner, 95) for owner in (b, c)]
        burst = [
            _pending(at + timedelta(seconds=i + 2), a if i % 2 else other_a, 95) for i in range(55)
        ]
        async with database.session_factory.begin() as db:
            db.add_all(creators)
            await db.flush()
            db.add_all(contents)
            await db.flush()
            db.add_all([*old, *sparse, *burst])

        queries: list[tuple[str, dict[str, object]]] = []

        def capture(
            conn: object, cursor: object, sql: str, params: dict[str, object], *args: object
        ) -> None:
            if sql.startswith("SELECT") and "FROM finintel.tasks" in sql:
                queries.append((sql, params))

        runtime = _runtime(database)
        event.listen(connection.sync_connection, "before_cursor_execute", capture)
        try:
            first = await runtime._waiting_task_ids(limit=100)
            second = await runtime._waiting_task_ids(limit=100)
        finally:
            event.remove(connection.sync_connection, "before_cursor_execute", capture)
        third = await runtime._waiting_task_ids(limit=100)
        restarted = await _runtime(database)._waiting_task_ids(limit=100)
        oldest = sorted(task.id for task in old)
        for page in (first, second, third, restarted):
            assert len(page) == len(set(page)) == 100
            assert {task.id for task in sparse} <= set(page)
        assert first[::2] == oldest[:50]
        assert second[::2] == oldest[50:100]
        assert third[0] == oldest[-1]
        assert restarted == first
        assert set(first[1:6:2]) == {burst[-1].id, sparse[0].id, sparse[1].id}

        assert queries, "未捕获实际候选查询"
        for index, (sql, params) in enumerate(queries, 1):
            plan = await connection.exec_driver_sql("EXPLAIN (COSTS OFF) " + sql, params)
            print(f"候选查询 {index}", *plan.scalars(), sep="\n")


def test_concurrent_pause_prevents_dispatch_after_row_lock() -> None:
    asyncio.run(_locked_head(pause=True))


def test_locked_head_does_not_delay_independent_task() -> None:
    asyncio.run(_locked_head(pause=False))


async def _locked_head(*, pause: bool) -> None:
    async with _isolated_database() as database:
        at = datetime(2020, 1, 1, tzinfo=UTC)
        head, peer = _pending(at), _pending(at + timedelta(seconds=1))
        async with database.session_factory.begin() as db:
            db.add_all([head, peer])

        runtime = _runtime(database)
        assert await runtime._waiting_task_ids(limit=2) == [head.id, peer.id]
        blocked = text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted "
            "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
        )
        async with asyncio.TaskGroup() as group, database.session_factory.begin() as holder:
            locked = await holder.get(Task, head.id, with_for_update=True)
            assert locked is not None
            if pause:
                locked.control = "paused"
                await holder.flush()
            release = group.create_task(runtime.release_waiting_tasks(limit=2))
            # 等实际锁等待或生产调用完成。只观测事务先后关系，不用睡眠时长判定成功。
            while not release.done() and not await holder.scalar(blocked):
                await asyncio.wait({release}, timeout=0.01)
            peer_before_unlock = await holder.scalar(select(Task.state).where(Task.id == peer.id))

        # 若争用项本轮让行，重启复查时必须仍能接续。已暂停项不得重发。
        resumed = await _runtime(database).release_waiting_tasks(limit=2)
        expected = {peer.id} if pause else {head.id, peer.id}
        assert release.result() + resumed == len(expected)
        async with database.session() as db:
            rows = (
                await db.execute(
                    select(Task.id, Task.state, Task.control, Task.dispatch_generation).where(
                        Task.id.in_([head.id, peer.id])
                    )
                )
            ).all()
            assert {
                key: (state, control, generation) for key, state, control, generation in rows
            } == {
                peer.id: ("QUEUED", "none", 1),
                head.id: ("PENDING", "paused", 0) if pause else ("QUEUED", "none", 1),
            }
            messages = (
                await db.scalars(
                    select(Outbox.payload).where(
                        Outbox.payload["task_id"].astext.in_([str(head.id), str(peer.id)])
                    )
                )
            ).all()
            assert len(messages) == len(expected)
            assert {item["task_id"] for item in messages} == {str(key) for key in expected}
            assert all(item["dispatch_generation"] == 1 for item in messages)
        if not pause:
            assert peer_before_unlock == "QUEUED", "首项锁仍持有时，独立待办未能入队"
