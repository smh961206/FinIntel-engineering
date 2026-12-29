"""在内存 SQLite 执行生产候选查询；事务、队列和外呼均不连接真实服务。"""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest
from sqlalchemy import Connection, Select, create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Session

from finintel.app_runtime import RuntimeContext
from finintel.db.models import Task
from finintel.entrypoints import scheduler as service
from finintel.recording import replica_policy, replica_probe, replica_scheduler
from finintel.runtime import scheduler
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import DispatchReport, OutboxClaim, OutboxDispatcher
from finintel.runtime.scheduler import scheduler_tick
from finintel.runtime.service import TaskRuntime
from finintel.runtime.worker_catchup import SchedulerRuntime
from finintel.runtime_settings import STORAGE_KEY
from finintel.transcription.capacity import asr_capacity


@pytest.fixture
def db() -> Iterator[Connection]:
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS finintel")
        conn.exec_driver_sql("CREATE TABLE finintel.contents (id TEXT, creator_id TEXT)")
        conn.exec_driver_sql(
            """CREATE TABLE finintel.tasks (
                id TEXT PRIMARY KEY, content_id TEXT, priority INTEGER, available_at TEXT,
                state TEXT DEFAULT 'RETRY_WAITING', control TEXT DEFAULT 'none',
                control_reason TEXT, result_manifest TEXT DEFAULT '{}')"""
        )
        conn.exec_driver_sql("INSERT INTO finintel.contents VALUES ('a','A'),('b','B'),('c','A')")
        for clock in ("clock_timestamp", "statement_timestamp"):
            conn.connection.create_function(clock, 0, lambda: "2030-01-01 00:00:00.000000")
        yield conn
    engine.dispose()


def runtime_for(db: Connection) -> SchedulerRuntime:
    session = AsyncMock()
    session.execute.side_effect = db.execute
    session.scalar.side_effect = db.scalar
    database = Mock()
    database.session_factory.return_value = session
    return SchedulerRuntime(database, limits=load_runtime_config().queues.limits)


def insert(db: Connection, ids: range, content: str, priority: int = 0, seconds: int = 0) -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    db.exec_driver_sql(
        "INSERT INTO finintel.tasks(id,content_id,priority,available_at) VALUES (?,?,?,?)",
        [(UUID(int=i).hex, content, priority, at.strftime("%Y-%m-%d %H:%M:%S.%f")) for i in ids],
    )


def test_blocked_head_cannot_hide_old_work_or_other_creators(db: Connection) -> None:
    runtime = runtime_for(db)
    insert(db, range(1, 501), "a", priority=95)
    db.exec_driver_sql("UPDATE finintel.tasks SET state='WAITING_DEPENDENCY'")
    insert(db, range(501, 502), "c", priority=10)
    seen: set[int] = set()
    for tick in range(11):
        first = 1000 + tick * 200
        insert(db, range(first, first + 1), "b", priority=95, seconds=tick + 1)
        insert(db, range(first + 1, first + 200), "a", priority=95, seconds=tick + 2)
        page = asyncio.run(runtime._waiting_task_ids(limit=100))
        assert len(set(page)) == len(page) == 100
        seen.update(key.int for key in page)
        assert UUID(int=first) in page
        assert any(key.int > first for key in page)
    assert set(range(1, 502)) <= seen


def test_scheduler_entrypoint_uses_fair_selection(
    db: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    insert(db, range(1, 301), "a")
    insert(db, range(301, 302), "b", seconds=1)
    monkeypatch.setenv("FININTEL_DATABASE_URL", "postgresql+psycopg://fixture/db")
    with (
        patch.object(scheduler, "Database", autospec=True) as database,
        patch.object(scheduler, "ProcrastinateGateway"),
        patch.object(scheduler, "OutboxDispatcher", autospec=True) as dispatcher,
        patch.object(scheduler, "resume_live_media_cleanup"),
        patch.object(TaskRuntime, "_lock_waiting_candidate", return_value=None) as lock,
    ):
        database.return_value.session_factory = runtime_for(db).database.session_factory
        dispatcher.return_value.dispatch_once.return_value = DispatchReport()
        assert asyncio.run(scheduler.run_scheduler(once=True)) == 0
        assert lock.await_count == 100
        assert [call.args[1].int for call in lock.await_args_list[:2]] == [1, 301]


@pytest.mark.parametrize("approved", [False, True])
def test_compose_scheduler_uses_fair_selection(
    db: Connection, tmp_path: Path, approved: bool
) -> None:
    assert replica_policy.APPROVED is None
    release = replica_policy.Release(datetime.now(UTC), tmp_path, "fixture") if approved else None
    insert(db, range(1, 301), "a")
    insert(db, range(301, 302), "b", seconds=1)
    context = Mock(database=runtime_for(db).database, close=AsyncMock())
    watchers: list[asyncio.Task[object]] = []

    async def inspect_tasks(**kwargs: object) -> None:
        names = {"recording-envelopes", "closeout-audit", "business-inspection"}
        if approved:
            names.add("recording-replicas")
        watchers.extend(
            task
            for task in asyncio.all_tasks()
            if task.get_name() in names | {"recording-replicas"}
        )
        assert {task.get_name() for task in watchers} == names

    config = load_runtime_config()
    with (
        patch.object(RuntimeContext, "build", return_value=context),
        patch.object(service, "runtime_config_from_environment", return_value=config),
        patch.object(service, "require_recovery_marker"),
        patch.object(service, "queue_database_url", return_value="fixture"),
        patch.object(service, "ProcrastinateGateway"),
        patch.object(service, "run_scheduler_loop", side_effect=inspect_tasks) as loop,
        patch.object(service, "watch_envelopes") as envelopes,
        patch.object(replica_policy, "APPROVED", release),
        patch.object(replica_scheduler, "watch") as replicas,
        patch.object(service, "audit_closed_sessions") as audit,
        patch.object(service, "patrol"),
        patch.object(service, "write_heartbeat"),
        patch.object(asyncio, "get_running_loop", return_value=Mock()),
    ):
        asyncio.run(service.run_scheduler_service())
    if approved:
        replicas.assert_called_once_with(context.database, context.settings.deployment.media_dir)
    else:
        replicas.assert_not_called()
    envelopes.assert_called_once_with(context.database, context.settings.deployment.media_dir)
    audit.assert_called_once_with(context.database)
    assert all(task.done() for task in watchers)
    context.close.assert_awaited_once()
    assert loop.await_args is not None
    runtime = loop.await_args.kwargs["runtime"]
    page = asyncio.run(runtime._waiting_task_ids(limit=100))
    assert [key.int for key in page[:2]] == [1, 301]


def test_replica_probe_keeps_verified_parent_until_watcher_starts() -> None:
    # 父进程在身份检查后、守护线程启动前退出。不得把收养进程认作调度器。
    with (
        patch.object(replica_probe, "os") as process,
        patch.object(replica_probe, "Thread") as thread,
    ):
        process.getpid.return_value = 200
        process.getsid.return_value = 200
        process.getppid.side_effect = [100, 1]
        replica_probe._guard_parent(100)
        thread.assert_called_once_with(target=replica_probe._watch_parent, args=(100,), daemon=True)
        thread.return_value.start.assert_called_once()
        replica_probe._watch_parent(100)
        process.killpg.assert_called_once_with(200, signal.SIGKILL)
        process.getsid.return_value = 300
        with pytest.raises(SystemExit):
            replica_probe._guard_parent(100)
        assert thread.call_count == 1


def test_ordinary_page_matches_runtime_filters_and_priority(db: Connection) -> None:
    runtime = runtime_for(db)
    insert(db, range(1, 11), "a")
    insert(db, range(11, 12), "b", priority=100)
    db.exec_driver_sql(
        """UPDATE finintel.tasks SET
        state = CASE rowid WHEN 1 THEN 'PENDING' WHEN 2 THEN 'WAITING_DEPENDENCY'
            WHEN 3 THEN 'WAITING_BUDGET' WHEN 4 THEN 'WAITING_AUTH' WHEN 5 THEN 'WAITING_AUTH'
            WHEN 6 THEN 'QUEUED' WHEN 7 THEN 'RUNNING' ELSE state END,
        result_manifest = CASE WHEN rowid = 5 THEN '{"wait_reason":"analysis_model_unavailable"}'
            ELSE '{}' END,
        control = CASE WHEN rowid = 8 THEN 'paused' ELSE 'none' END,
        control_reason = CASE WHEN rowid = 9 THEN 'unknown_external_side_effect' END,
        available_at = CASE WHEN rowid = 10 THEN '2031-01-01' ELSE available_at END"""
    )
    expected = asyncio.run(TaskRuntime._waiting_task_ids(runtime, limit=100))
    assert [key.int for key in expected] == [11, 1, 2, 3, 5]
    assert asyncio.run(runtime._waiting_task_ids(limit=100)) == expected
    assert asyncio.run(runtime._waiting_task_ids(limit=0)) == []


def test_sweep_wraps_despite_arrivals_and_restart_does_not_skip(db: Connection) -> None:
    runtime = runtime_for(db)
    insert(db, range(1, 10), "a")
    for tick in range(6):
        now = f"2030-01-01 00:00:0{tick}.000000"
        for clock in ("clock_timestamp", "statement_timestamp"):
            db.connection.create_function(clock, 0, lambda now=now: now)
        db.exec_driver_sql(
            "INSERT INTO finintel.tasks(id,content_id,priority,available_at) VALUES (?,?,?,?)",
            [(UUID(int=i).hex, "b", 100, now) for i in range(100 + 5 * tick, 105 + 5 * tick)],
        )
        page = asyncio.run(runtime._waiting_task_ids(limit=6))
        assert page[0].int == [1, 4, 7, 100, 103, 1][tick]
        assert len(set(page)) == len(page) == 6
    assert asyncio.run(runtime_for(db)._waiting_task_ids(limit=6))[0].int == 1


def test_only_waiting_candidates_skip_locked_rows() -> None:
    session = AsyncMock()
    database = Mock()
    database.session_factory.return_value = session
    runtime = SchedulerRuntime(database, limits=load_runtime_config().queues.limits)
    head, peer = UUID(int=1), UUID(int=2)
    # 第一项争用，第二项在取候选后暂停。两项都不得写入 Outbox。
    session.scalar.side_effect = [None, Task(id=peer, control="paused"), None]
    with (
        patch.object(runtime, "_waiting_task_ids", return_value=[head, peer]),
        patch("finintel.runtime.service.task_and_outbox") as enqueue,
    ):
        assert asyncio.run(runtime.release_waiting_tasks()) == 0
    enqueue.assert_not_awaited()
    # 非候选路径仍阻塞加锁，不能把争用误判为任务不存在。
    asyncio.run(runtime._lock_task(session, head))
    dialect: type[Dialect] = postgresql.dialect
    first, second, ordinary = [
        call.args[0].compile(dialect=dialect()) for call in session.scalar.await_args_list
    ]
    assert head in first.params.values()
    assert peer in second.params.values()
    assert str(first).endswith("FOR UPDATE SKIP LOCKED")
    assert str(second).endswith("FOR UPDATE SKIP LOCKED")
    assert str(ordinary).endswith("FOR UPDATE")


def test_tick_rechecks_budget_dependencies_and_unknown_charges(db: Connection) -> None:
    runtime = runtime_for(db)
    insert(db, range(1, 7), "a")
    db.exec_driver_sql(
        """UPDATE finintel.tasks SET state='WAITING_BUDGET',
        available_at=CASE WHEN rowid=2 THEN '2031-01-01' ELSE available_at END,
        result_manifest=CASE WHEN rowid=3 THEN '{"side_effect_state":"submitted"}'
            ELSE '{}' END"""
    )
    for table in (
        "task_attempts(id, task_id, attempt_no)",
        "agent_runs(id, task_attempt_id)",
        "tool_calls(id,agent_run_id)",
        "usage_reservations(id, agent_run_id, state,tool_call_id)",
        "task_dependencies(task_id, depends_on_id, join_policy)",
    ):
        db.exec_driver_sql(f"CREATE TABLE finintel.{table}")
    db.exec_driver_sql("INSERT INTO finintel.task_attempts VALUES (1,?,1)", (UUID(int=4).hex,))
    db.exec_driver_sql("INSERT INTO finintel.agent_runs VALUES (1,1)")
    db.exec_driver_sql("INSERT INTO finintel.usage_reservations VALUES (1,1,'unknown',NULL)")
    db.exec_driver_sql(
        "INSERT INTO finintel.task_dependencies VALUES (?,?,'success')",
        (UUID(int=5).hex, UUID(int=4).hex),
    )
    tasks = {
        UUID(hex=row.id): Task(
            id=UUID(hex=row.id),
            kind="live_segment.asr",
            state=row.state,
            control=row.control,
            result_manifest=json.loads(row.result_manifest),
            dispatch_generation=2,
            available_at=datetime.fromisoformat(row.available_at).replace(tzinfo=UTC),
        )
        for row in db.exec_driver_sql("SELECT * FROM finintel.tasks")
    }
    # 候选查询和加锁之间第六项已暂停。
    tasks[UUID(int=6)].control = "paused"
    dispatcher = Mock(spec=OutboxDispatcher)
    dispatcher.dispatch_once.return_value = DispatchReport(published=1)
    with (
        patch.object(runtime, "_lock_waiting_candidate", side_effect=lambda _, key: tasks[key]),
        patch("finintel.runtime.service.task_and_outbox") as enqueue,
        patch.object(runtime, "_append_task_event") as event,
    ):
        assert asyncio.run(scheduler_tick(runtime=runtime, dispatcher=dispatcher)) == (1, 1)
    event.assert_awaited_once()
    assert event.call_args.kwargs["reason"] == "budget_resume_gate"
    enqueue.assert_awaited_once()
    assert enqueue.call_args.kwargs["outbox_payload"] == {
        "task_id": str(UUID(int=1)),
        "dispatch_generation": 3,
    }
    assert [task.id.int for task in tasks.values() if task.state == "QUEUED"] == [1]
    dispatcher.dispatch_once.assert_awaited_once_with()


@pytest.mark.parametrize(("arrivals", "remaining"), [(10, 0), (50, 120), (60, 160)])
def test_direct_outbox_backlog_depends_on_arrival_rate(
    db: Connection, arrivals: int, remaining: int
) -> None:
    """真实 FIFO 选取和默认批量。模拟租约写入及成功投递，不模拟真实耗时。"""
    db.exec_driver_sql(
        """CREATE TABLE finintel.outbox (
            id TEXT PRIMARY KEY, dedup_key TEXT, topic TEXT, payload TEXT DEFAULT '{}',
            available_at TEXT, lease_until TEXT, lease_token TEXT,
            attempts INTEGER DEFAULT 0, published_at TEXT, created_at TEXT)"""
    )

    def append(start: int, count: int, tick: int) -> None:
        db.exec_driver_sql(
            "INSERT INTO finintel.outbox(id, available_at) VALUES (?,?)",
            [(UUID(int=i).hex, f"2026-01-01 00:00:0{tick}") for i in range(start, start + count)],
        )

    published: list[int] = []

    async def dispatch(claim: OutboxClaim) -> DispatchReport:
        published.append(claim.outbox_id.int)
        db.exec_driver_sql(
            "UPDATE finintel.outbox SET published_at=clock_timestamp() WHERE id=?",
            (claim.outbox_id.hex,),
        )
        return DispatchReport(published=1)

    runtime = runtime_for(db)
    session = AsyncMock()
    database = Mock()
    database.session_factory.return_value = session
    dispatcher = OutboxDispatcher(database, Mock())
    append(1, 120, 0)
    with (
        Session(db, autoflush=False) as orm,
        patch.object(dispatcher, "_dispatch_claim", side_effect=dispatch),
    ):
        session.execute.side_effect = lambda stmt, *_: (
            orm.execute(stmt) if isinstance(stmt, Select) else None
        )
        for tick in range(1, 5):
            append(121 + (tick - 1) * arrivals, arrivals, tick)
            released, sent = asyncio.run(scheduler_tick(runtime=runtime, dispatcher=dispatcher))
            assert released == 0
            assert sent == min(50, 120 + tick * arrivals - (tick - 1) * 50)
    assert published == list(range(1, 121 + 4 * arrivals - remaining))
    assert (
        db.exec_driver_sql(
            "SELECT count(*) FROM finintel.outbox WHERE published_at IS NULL"
        ).scalar_one()
        == remaining
    )


def test_asr_capacity_remains_per_session_and_global(db: Connection) -> None:
    config = load_runtime_config()
    per_session = config.queues.limits.asr_per_session
    total = config.queues.queues["realtime_asr"].concurrency
    db.connection.create_function("pg_advisory_xact_lock", 2, lambda *_: None)
    db.exec_driver_sql("ALTER TABLE finintel.tasks ADD COLUMN kind TEXT DEFAULT 'live_segment.asr'")
    db.exec_driver_sql("CREATE TABLE finintel.live_sessions(content_id TEXT, ended_at TEXT)")
    db.exec_driver_sql("CREATE TABLE finintel.settings(key TEXT PRIMARY KEY, value JSON)")
    db.exec_driver_sql(
        "CREATE TABLE finintel.task_attempts(task_id TEXT, state TEXT, lease_expires_at TEXT)"
    )
    first, second = UUID(int=20), UUID(int=21)
    insert(db, range(1, per_session + 1), first.hex)
    insert(db, range(per_session + 1, total + 1), second.hex)
    session = AsyncMock()
    session.execute.side_effect = db.execute
    session.scalar.side_effect = db.scalar

    def allowed(content_id: UUID) -> bool:
        return asyncio.run(asr_capacity(session, Task(content_id=content_id), config))

    db.exec_driver_sql(
        "INSERT INTO finintel.task_attempts SELECT id,'RUNNING','2031-01-01' "
        "FROM finintel.tasks WHERE content_id=?",
        (first.hex,),
    )
    assert not allowed(first)
    assert allowed(second)
    db.exec_driver_sql(
        "INSERT INTO finintel.task_attempts SELECT id,'RUNNING','2031-01-01' "
        "FROM finintel.tasks WHERE content_id=?",
        (second.hex,),
    )
    assert not allowed(second)
    db.exec_driver_sql("UPDATE finintel.task_attempts SET state='SUCCEEDED' WHERE rowid=1")
    assert allowed(first)
    # 同场运行中按已保存的上限，关场仍受全局容量约束。
    db.exec_driver_sql(
        "INSERT INTO finintel.settings VALUES (?,?)",
        (STORAGE_KEY, json.dumps({"values": {"asr_per_session": 1}})),
    )
    assert not allowed(first)
    db.exec_driver_sql("INSERT INTO finintel.live_sessions VALUES (?, '2030-01-01')", (first.hex,))
    assert allowed(first)
    db.exec_driver_sql("UPDATE finintel.task_attempts SET state='RUNNING' WHERE rowid=1")
    assert not allowed(first)
