"""M1-14 离线验证适配器、扫描边界和在线维护；锁与提交另用隔离 PG 验证。"""

import asyncio
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from finintel.db.models import Task
from finintel.live_maintenance import live_maintenance
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager, _has_provider_risk, _safe_dispatch_manifest

DIALECT = postgresql.dialect()  # type: ignore[no-untyped-call]


def test_queue_liveness_for_current_dispatch_only() -> None:
    # 在内存运行适配器生成的查询，固定数据库时钟。无需启动 Worker 或连接 PG。
    app = Mock()
    gateway = ProcrastinateGateway("", app=app)
    query = select(Task.id).where(gateway.live_dispatch_clause(stalled_seconds=30))
    sql = str(query.compile(dialect=DIALECT, compile_kwargs={"literal_binds": True}))
    db = sqlite3.connect(":memory:")
    try:
        db.create_function("statement_timestamp", 0, lambda: 100)
        db.create_function("make_interval", 7, lambda *args: args[-1])
        db.executescript("""
            ATTACH DATABASE ':memory:' AS finintel;
            ATTACH DATABASE ':memory:' AS procrastinate;
            CREATE TABLE finintel.tasks(id TEXT, dispatch_generation INT);
            CREATE TABLE procrastinate.procrastinate_jobs(
                queueing_lock TEXT, status TEXT, worker_id INT);
            CREATE TABLE procrastinate.procrastinate_workers(id INT, last_heartbeat INT);
            INSERT INTO procrastinate.procrastinate_workers VALUES (1, 69), (2, 70), (3, 99);
        """)
        for name in ("todo", "dead", "gone", "old", "edge", "busy", "done", "mixed", "none"):
            db.execute("INSERT INTO finintel.tasks VALUES (?, 2)", (name,))
        db.executemany(
            "INSERT INTO procrastinate.procrastinate_jobs VALUES (?, ?, ?)",
            [
                ("task:todo:2", "todo", None),
                ("task:dead:2", "doing", 1),
                ("task:gone:2", "doing", None),
                ("task:old:1", "doing", 3),
                ("task:edge:2", "doing", 2),
                ("task:busy:2", "doing", 3),
                ("task:done:2", "succeeded", 3),
                ("task:mixed:2", "doing", 1),
                ("task:mixed:2", "todo", None),
            ],
        )
        assert {row[0] for row in db.execute(sql)} == {"todo", "edge", "busy", "mixed"}
        app.open_async.assert_not_called()
    finally:
        db.close()


def test_prior_provider_risk_includes_tool_only_and_ledger_evidence() -> None:
    task_id = uuid4()
    query = select(_has_provider_risk(task_id))
    sql = str(query.compile(dialect=DIALECT, compile_kwargs={"literal_binds": True}))
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            ATTACH DATABASE ':memory:' AS finintel;
            CREATE TABLE finintel.task_attempts(id INT, task_id TEXT);
            CREATE TABLE finintel.agent_runs(id INT, task_attempt_id INT, state TEXT);
            CREATE TABLE finintel.tool_calls(id INT, agent_run_id INT);
            CREATE TABLE finintel.usage_reservations(
                id INT, agent_run_id INT, tool_call_id INT, state TEXT);
            CREATE TABLE finintel.usage_ledger(id INT, reservation_id INT);
            INSERT INTO finintel.agent_runs VALUES (1, 1, 'FAILED'), (2, 2, 'UNKNOWN_EXTERNAL');
            INSERT INTO finintel.tool_calls VALUES (10, 1);
            INSERT INTO finintel.usage_reservations VALUES (20, NULL, 10, 'released');
        """)
        db.executemany(
            "INSERT INTO finintel.task_attempts VALUES (?, ?)",
            [(1, str(task_id)), (2, str(uuid4()))],
        )
        assert db.execute(sql).fetchone() == (0,)
        for state in ("reserved", "submitted", "unknown", "settled", "released"):
            db.execute("UPDATE finintel.usage_reservations SET state = ?", (state,))
            assert db.execute(sql).fetchone() == (int(state != "released"),)
        db.execute("INSERT INTO finintel.usage_ledger VALUES (30, 20)")
        assert db.execute(sql).fetchone() == (1,)
    finally:
        db.close()


@pytest.mark.parametrize(
    "manifest",
    [
        {"side_effect_state": "confirmed"},
        {"failure": {"side_effect_state": "unknown"}},
        {"recovery": {"side_effect_state": "submitted"}},
        {"workflows": {"summary": {"inflight": ["chapter"]}}},
        {"side_effect_state": "unexpected"},
    ],
)
def test_unsafe_prior_effect_is_not_replayed(manifest: dict[str, object]) -> None:
    task = Task(result_manifest=manifest)
    assert not _safe_dispatch_manifest(task)


def test_unpaid_checkpoint_is_preserved() -> None:
    task = Task(
        result_manifest={"side_effect_state": "not_sent", "workflows": {"v1": {"steps": {"a": 1}}}}
    )
    assert _safe_dispatch_manifest(task)
    assert task.result_manifest["workflows"]["v1"]["steps"] == {"a": 1}


@pytest.mark.parametrize("limit", [0, -1, 501])
def test_invalid_limit_fails_before_database_access(limit: int) -> None:
    manager = RecoveryManager(Mock(), Mock(), Mock(), dispatch_reconcile_seconds=30)
    with pytest.raises(ValueError, match="批量"):
        asyncio.run(manager.recover_lost_dispatches(limit=limit))


def test_idle_page_uses_one_statement_and_no_cost_scan() -> None:
    database = MagicMock()
    session = database.session.return_value.__aenter__.return_value
    session.execute = AsyncMock(return_value=[])
    runtime = Mock()
    runtime.limits.heartbeat_seconds = 10
    app = Mock()
    manager = RecoveryManager(
        database, runtime, ProcrastinateGateway("", app=app), dispatch_reconcile_seconds=30
    )
    assert asyncio.run(manager.recover_lost_dispatches(limit=32, live_only=True)) == 0
    session.execute.assert_awaited_once()
    query = session.execute.await_args.args[0]
    sql = str(query.compile(dialect=DIALECT, compile_kwargs={"literal_binds": True}))
    assert "usage_reservations" not in sql
    assert "live.summary" in sql
    assert sql.index("procrastinate_jobs") < sql.index("LIMIT 32")
    app.open_async.assert_not_called()


def test_online_scans_are_bounded_independent_and_cancelled(tmp_path: Path) -> None:
    async def check() -> None:
        recovery = Mock(spec=RecoveryManager)
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def block(**kwargs: object) -> int:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
            return 0

        recovery.recover_lost_dispatches.side_effect = block
        recovery.recover_expired_leases.side_effect = OSError("模拟租约扫描故障")
        with (
            patch("finintel.live_maintenance.reconcile_page"),
            patch("finintel.live_maintenance.recover_page"),
            patch("finintel.live_maintenance.release_terminal_holds", return_value=(0, None)),
            patch("finintel.live_maintenance.index_page"),
            patch("finintel.live_maintenance.schedule_page"),
        ):
            async with live_maintenance(Mock(), Mock(), tmp_path, recovery=recovery):
                await asyncio.wait_for(started.wait(), 2)
                recovery.recover_lost_dispatches.assert_awaited_once_with(limit=32, live_only=True)
                recovery.recover_expired_leases.assert_awaited_once_with(limit=32, live_only=True)
            assert stopped.is_set()

    asyncio.run(check())
