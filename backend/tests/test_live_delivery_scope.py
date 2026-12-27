"""只编译合成任务，验证分页限制进入交付和恢复集合，而非只限制最外层。"""

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

from sqlalchemy.dialects.postgresql.psycopg import PGDialectAsync_psycopg
from sqlalchemy.sql import Select

from finintel.db.models import Task
from finintel.live_health import stage_overview
from finintel.live_read import SessionView, _page_task_states
from finintel.runtime.task_delivery import read_delivery


def _sql(query: Select[tuple[Any, ...]]) -> str:
    compiled = query.compile(
        dialect=PGDialectAsync_psycopg(), compile_kwargs={"render_postcompile": True}
    )
    sql = " ".join(str(compiled).split())
    assert "FOR UPDATE" not in sql
    assert "delivery_owner.state = 'PARTIAL_SUCCESS'" in sql
    assert sql.count("FROM finintel.tasks AS delivery_owner") == 1
    assert "finintel.usage_reservations" in sql
    return sql


def test_list_and_detail_scope_both_materialized_sets() -> None:
    first, second = UUID(int=7), UUID(int=8)
    db = AsyncMock()
    db.execute.return_value = []
    page = [cast(SessionView, SimpleNamespace(content_id=key)) for key in (first, second)]
    asyncio.run(_page_task_states(db, page))
    db.execute.assert_awaited_once()
    asyncio.run(stage_overview(db, first))
    for call, ids in zip(db.execute.await_args_list[:2], ([first, second], [first]), strict=True):
        query = call.args[0]
        sql = _sql(query)
        assert "delivery_owner.content_id IN (" in sql
        assert "finintel.tasks.state = 'FAILED' AND finintel.tasks.content_id IN (" in sql
        assert "tasks_1.content_id = finintel.tasks.content_id" in sql
        assert ".same_workflow IS NOT true" in sql
        assert "tasks_1.created_at > finintel.tasks.created_at" in sql
        assert str(first) not in sql
        values = list(query.compile(dialect=PGDialectAsync_psycopg()).params.values())
        assert values.count(ids) >= 2
        assert [second] not in values


def test_task_page_only_partial_needs_no_recovery_join() -> None:
    task = Task(id=UUID(int=11), state="PARTIAL_SUCCESS")
    db = AsyncMock()
    db.execute.return_value = [(task.id, "SUCCESS", False)]
    assert asyncio.run(read_delivery(db, [task])) == ({task.id}, set())
    sql = _sql(db.execute.await_args.args[0])
    assert "delivery_owner.state = 'PARTIAL_SUCCESS' AND delivery_owner.id IN (" in sql
    assert "FROM finintel.tasks JOIN finintel.tasks AS" not in sql
    assert task.state == "PARTIAL_SUCCESS"


def test_failed_page_keeps_possible_successors_outside_page() -> None:
    failed = Task(id=UUID(int=12), state="FAILED", content_id=UUID(int=7))
    db = AsyncMock()
    db.execute.return_value = [(failed.id, "FAILED", True)]
    assert asyncio.run(read_delivery(db, [failed])) == (set(), {failed.id})
    sql = _sql(db.execute.await_args.args[0])
    assert "finintel.tasks.state = 'FAILED' AND finintel.tasks.id IN (" in sql
    assert "delivery_owner.content_id IN (" in sql
    assert "tasks_1.content_id = finintel.tasks.content_id" in sql
    # 仅允许关联已核验集合，不能把后继 ID 限定在分页的绑定参数中。
    assert sql.count("tasks_1.id IN (") == sql.count("tasks_1.id IN (SELECT ") == 1
    assert "summary_publisher" in sql
    assert (
        "manual_reconciliation_required"
        in db.execute.await_args.args[0].compile(dialect=PGDialectAsync_psycopg()).params.values()
    )
