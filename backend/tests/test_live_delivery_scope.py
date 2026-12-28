"""只编译合成任务，验证分页限制进入交付和恢复集合，而非只限制最外层。"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

from sqlalchemy.dialects.postgresql.psycopg import PGDialectAsync_psycopg
from sqlalchemy.engine import Dialect
from sqlalchemy.sql import Select

from finintel.db.models import Task
from finintel.live_health import stage_overview
from finintel.live_read import SessionView, _page_task_states
from finintel.runtime.task_delivery import read_delivery

PG_DIALECT: type[Dialect] = PGDialectAsync_psycopg


def _sql(query: Select[tuple[Any, ...]]) -> str:
    compiled = query.compile(dialect=PG_DIALECT(), compile_kwargs={"render_postcompile": True})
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
        if ids == [first]:
            assert call.args[1] == {"stage_content": first}
            query = query.params(**call.args[1])
        sql = _sql(query)
        assert "delivery_owner.content_id IN (" in sql
        assert "finintel.tasks.state = 'FAILED' AND finintel.tasks.content_id IN (" in sql
        assert "tasks_1.content_id = finintel.tasks.content_id" in sql
        assert ".same_workflow IS NOT true" in sql
        assert "tasks_1.created_at > finintel.tasks.created_at" in sql
        assert str(first) not in sql
        values = list(query.compile(dialect=PG_DIALECT()).params.values())
        if ids == [first]:
            # 交付、恢复、尝试与主查询必须引用同一个绑定值。
            assert sql.count("content_id IN (%(stage_content)s::UUID)") == 2
            assert sql.count("content_id = %(stage_content)s::UUID") == 2
            assert query.compile(dialect=PG_DIALECT()).params["stage_content"] == first
            assert second not in values
        else:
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
        in db.execute.await_args.args[0].compile(dialect=PG_DIALECT()).params.values()
    )


def test_overview_skips_full_manifest_and_segment_scan_for_healthy_rows() -> None:
    now = datetime(2026, 12, 27, tzinfo=UTC)
    db = AsyncMock()
    db.execute.side_effect = [
        [
            ("live.summary", "SUCCESS", UUID(int=1), now, now, None, None, 1),
            ("live_segment.correct", "SUCCESS", UUID(int=2), now, now, None, None, 2),
            ("live_segment.correct", "RECOVERED", UUID(int=3), now, now, None, {}, 1),
            ("legacy.final_timeline", "SUCCESS", UUID(int=4), now, now, None, None, 1),
        ],
        [],
    ]
    health, tasks = asyncio.run(stage_overview(db, UUID(int=7)))
    db.execute.assert_awaited_once()
    assert {key for _, _, key in tasks} == {UUID(int=1), UUID(int=2)}
    correct, summary = health
    assert (correct.retries, correct.failures, summary.state) == (1, 1, "SUCCESS")
    query = db.execute.await_args.args[0].params(**db.execute.await_args.args[1])
    assert "THEN finintel.tasks.input_manifest END" in _sql(query)


def test_overview_fetches_only_referenced_failed_correction_segments() -> None:
    now = datetime(2026, 12, 27, tzinfo=UTC)
    content, segment = UUID(int=7), UUID(int=9)
    manifest = {"semantic_inputs": {"segment_id": str(segment)}}
    db = AsyncMock()
    db.execute.side_effect = [
        [
            ("live_segment.correct", state, UUID(int=i), now, now, None, manifest, 1)
            for i, state in enumerate(("FAILED", "PARTIAL_SUCCESS"), 1)
        ],
        [(segment, 3, 1000, 2000)],
    ]
    health, _ = asyncio.run(stage_overview(db, content))
    assert db.execute.await_count == 2
    query = db.execute.await_args.args[0]
    compiled = query.compile(dialect=PG_DIALECT())
    assert "transcript_segments.id IN" in str(compiled)
    assert "transcript_segments.content_id =" in str(compiled)
    assert [segment] in compiled.params.values()
    assert content in compiled.params.values()
    assert [item.sequence for item in health[0].issues] == [3, 3]


def test_bad_correction_reference_never_falls_back_to_all_segments() -> None:
    now = datetime(2026, 12, 27, tzinfo=UTC)
    db = AsyncMock()
    manifest = {"semantic_inputs": {"segment_id": "invalid", "sequence_no": 0}}
    db.execute.return_value = [
        ("live_segment.correct", "FAILED", UUID(int=1), now, now, None, manifest, 1),
    ]
    health, _ = asyncio.run(stage_overview(db, UUID(int=7)))
    db.execute.assert_awaited_once()
    issue = health[0].issues[0]
    assert issue.sequence == 0
    assert issue.start_ms is None
    assert issue.end_ms is None


def test_reading_stages_surface_issues_without_changing_overall_activity() -> None:
    first, second = UUID(int=7), UUID(int=8)
    db = AsyncMock()
    db.execute.return_value = [
        (first, "live_segment.correct", "RUNNING", False),
        (first, "live_segment.correct", "FAILED", False),
        (first, "live.topics", "RECOVERED", False),
        (first, "live.topics", "SUCCESS", False),
        (first, "live.summary", "RECONCILING", False),
        (first, "live.summary", "SUCCESS", True),
        (second, "live.summary", "SUCCESS", False),
        (second, "live_segment.asr", "WAITING_AUTH", False),
    ]
    page = [cast(SessionView, SimpleNamespace(content_id=key)) for key in (first, second)]
    asyncio.run(_page_task_states(db, page))
    db.execute.assert_awaited_once()
    assert page[0].ai_state == "RUNNING"
    assert page[1].ai_state == "PENDING"
    assert [(row.kind, row.state, row.has_report) for row in page[0].reading_stages] == [
        ("live_segment.correct", "FAILED", False),
        ("live.topics", "RECOVERED", False),
        ("live.summary", "RECONCILING", True),
    ]
    assert [(row.kind, row.state, row.has_report) for row in page[1].reading_stages] == [
        ("live_segment.asr", "PENDING", False),
        ("live.summary", "SUCCESS", False),
    ]
