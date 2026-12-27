"""任务中心交付状态只读投影。SQL 的实际执行另交隔离 PG17。"""

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.dialects.postgresql.asyncpg import dialect as asyncpg_dialect
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import aliased

from finintel.db.models import Task
from finintel.live_health import live_task_state
from finintel.runtime.service import TaskView, task_search_filter
from finintel.runtime.states import TaskState
from finintel.runtime.task_context import result_summary, task_scope
from finintel.runtime.task_delivery import (
    center_state,
    delivery_state,
    read_delivery,
    recovered_failure_clause,
)
from finintel.runtime.task_filters import TaskFilters, focus_clauses

PG: type[Dialect] = dialect
ASYNC_PG: type[Dialect] = asyncpg_dialect


def _task(kind: str = "live.summary", state: str = "PARTIAL_SUCCESS") -> Task:
    now = datetime.now(UTC)
    return Task(
        id=uuid4(),
        kind=kind,
        state=state,
        control="none",
        available_at=now,
        updated_at=now,
        revision=1,
        result_manifest={},
        input_manifest={},
    )


def _chapters() -> Task:
    task = _task()
    source = str(uuid4())
    task.input_manifest = {
        "external_side_effects": False,
        "semantic_inputs": {
            "summary_stage": "chapters",
            "code": "PT-010",
            "digest": "input",
            "recovered_from_task_id": source,
            "request_key": "chapter_page:0",
        },
    }
    output = {
        "title": "逐字稿摘录",
        "brief": "原文摘录：正文",
        "sections": [{"heading": "原文", "text": "正文", "anchor_refs": [str(uuid4())]}],
    }
    steps = {
        f"chapter_page:{i}": {"digest": "input", "output": output, "local": True} for i in range(7)
    }
    task.result_manifest = {
        "source_task_id": source,
        "chapters": [output],
        "output": output,
        "workflows": {"summary-v1": {"steps": steps, "inflight": []}},
    }
    return task


@pytest.mark.parametrize("state", ["FAILED", "CANCELLED", "RUNNING", "PARTIAL_SUCCESS"])
def test_projection_does_not_modify_storage_attempts_or_unfinished_tasks(state: str) -> None:
    task = _task(state=state)
    expected = "SUCCESS" if state == "PARTIAL_SUCCESS" else state
    assert TaskView(task, 3, delivered=True).dto().state == expected
    assert TaskView(task, 3).dto().state == task.state == state
    assert task.revision == 1


def test_chapter_scope_needs_evidence_for_every_page_and_the_total() -> None:
    task = _chapters()
    assert task_scope(task, delivered=True) == "分章整理 · 已处理 7/7 页 · 本地摘录"
    assert task_scope(task) == "分章整理 · 已处理 7 页 · 本地摘录"
    steps = task.result_manifest["workflows"]["summary-v1"]["steps"]
    del steps["chapter_page:3"]
    steps["chapter_page:5"]["digest"] = "stale"
    steps["chapter_page:2"]["output"] = {"sections": [{"text": "未引用"}]}
    assert task_scope(task) == "分章整理 · 已处理 4 页 · 本地摘录"


def test_batch_marks_original_failure_without_changing_its_error() -> None:
    task, failed = _chapters(), _task(state="FAILED")
    failed.control_reason = "ANALYSIS_FAILED"
    db = AsyncMock()
    db.execute.return_value = [(task.id, "SUCCESS", False), (failed.id, "FAILED", True)]
    delivered, recovered = asyncio.run(read_delivery(db, [task, failed]))
    assert delivered == {task.id}
    assert recovered == {failed.id}
    db.execute.assert_awaited_once()
    assert TaskView(failed, 1).dto().reason == "ANALYSIS_FAILED"
    assert task.state == "PARTIAL_SUCCESS"
    assert failed.state == "FAILED"


@pytest.mark.parametrize("candidate_valid", [True, False])
def test_evaluation_finished_is_separate_from_passing(*, candidate_valid: bool) -> None:
    task = _task("prompt.test.summary")
    side = {"valid": True, "model": "fixture", "elapsed_ms": 5, "output": {"result": 1}}
    task.result_manifest = {
        "prompt_review": {
            "task_code": "PT-010",
            "mode": "provider",
            "sample_version_ids": [str(uuid4())],
            "baseline": side,
            "candidate": {**side, "valid": candidate_valid},
            "safe_to_review": candidate_valid,
        }
    }
    assert result_summary(task) is None
    assert result_summary(task, delivered=True) == (
        "评测已完成，校验通过" if candidate_valid else "评测已完成，校验未通过"
    )
    task.result_manifest["prompt_review"]["candidate"]["cost_unknown"] = True
    assert result_summary(task, delivered=True) == "评测费用待对账"


def test_asr_diagnostic_requires_verified_completion() -> None:
    task = _task("live_segment.asr")
    task.result_manifest = {"empty_recovery": "still_empty"}
    assert result_summary(task) is None
    assert result_summary(task, delivered=True) == "识别已完成，增益重试后仍无文字"


def test_alias_query_and_filters_share_one_verified_cohort() -> None:
    other = aliased(Task, name="other")
    query = select(other.id, delivery_state(other))
    sql = str(query.compile(dialect=PG(), compile_kwargs={"literal_binds": True}))
    assert "other.state" in sql
    assert "finintel.tasks.state" not in sql
    for evidence in (
        "usage_ledger",
        "unknown",
        "VALIDATED",
        "jsonb_each",
        "report_key",
        "source_task_id",
        "safe_to_review",
        "JSONPATH",
    ):
        assert evidence in sql
    clauses = focus_clauses(datetime.now(UTC))
    search = task_search_filter("已完成")
    assert search is not None
    filtered = (
        TaskFilters(states=[TaskState.SUCCESS]).query().where(search, clauses["completed_today"])
    )
    query2 = filtered.add_columns(center_state(), recovered_failure_clause(), clauses["partial"])
    sql = str(query2.compile(dialect=PG(), compile_kwargs={"literal_binds": True}))
    assert sql.count("JOIN jsonb_each") == 1
    # 搜索、分面和恢复核验共用一批拒答。两张费用表都要先限制 ID，
    # 防止退化成对每条历史记录顺扫所有已结算的预留和账本。
    assert sql.count("FROM finintel.tasks AS review_owner") == 1
    for key in ("usage_reservations.agent_run_id", "usage_ledger.reservation_id"):
        assert sql.count(f"{key} = ANY (CAST((SELECT array_agg(") == 1
    assert "FOR UPDATE" not in sql


def test_live_notification_workflow_and_task_summary_share_delivery_evidence() -> None:
    other = aliased(Task)
    moving = (
        select(other.id)
        .where(
            other.content_id == Task.content_id, delivery_state(other).in_(("RUNNING", "SUCCESS"))
        )
        .correlate(Task)
        .exists()
    )
    attention = focus_clauses(datetime.now(UTC))["attention"]
    search = task_search_filter("已恢复")
    assert search is not None
    query = select(
        Task.id,
        live_task_state(),
        moving,
        attention,
        search,
        recovered_failure_clause(same_workflow=True),
    )
    sql = str(query.compile(dialect=PG(), compile_kwargs={"literal_binds": True}))
    assert sql.count("JOIN jsonb_each") == 1
    assert sql.count("FROM finintel.tasks AS delivery_owner") == 1
    assert sql.count("FROM finintel.tasks JOIN finintel.tasks AS") == 1
    assert "finintel.tasks.state = 'FAILED'" in sql
    assert "workflow_run_id = finintel.tasks.workflow_run_id" in sql
    assert sql.count("AS MATERIALIZED") == 5
    # 只按尚未恢复的不同后继 ID 读取正式报告，不能回到逐个候选对重复核验。
    assert ".direct IS NOT true" in sql
    assert ".same_workflow IS NOT true" in sql
    assert ".later_id AS later_id" in sql
    assert "UNION ALL" in sql
    assert sql.count("FROM finintel.tasks AS chapter_owner") == 1
    assert sql.count("jsonb_agg(DISTINCT") == 1
    assert "FROM jsonb_path_query(" not in sql
    assert "GROUP BY chapter_owner.id" in sql


def test_bound_live_and_task_queries_keep_rare_internal_states_visible_to_planner() -> None:
    focus = focus_clauses(datetime.now(UTC))
    term = "external.kind"
    for query in (
        select(Task.id, live_task_state()).where(Task.kind == term),
        select(Task.id, focus["attention"], focus["partial"]).where(Task.kind == term),
    ):
        compiled = query.compile(dialect=ASYNC_PG(), compile_kwargs={"render_postcompile": True})
        sql = str(compiled)
        for alias in ("delivery_owner", "chapter_owner", "review_owner"):
            assert f"{alias}.state = 'PARTIAL_SUCCESS'" in sql
        assert "finintel.tasks.state = 'FAILED'" in sql
        assert "usage_reservations.state IN ('reserved', 'submitted', 'unknown')" in sql
        assert "agent_runs.state = 'PARTIAL'" in sql
        assert term not in sql
        assert term in compiled.params.values()
