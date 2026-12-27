"""UI-037/041：按任务中心交付投影搜索，旧关键词不能放宽来源或命中同名标题。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.engine import Dialect

from finintel.db.models import Task
from finintel.runtime.service import TASK_STATE_LABELS, task_search_filter
from finintel.runtime.states import TaskState
from finintel.runtime.task_delivery import center_state, recovered_failure_clause
from finintel.runtime.task_filters import TaskFilters, focus_clauses

PG: type[Dialect] = dialect


@pytest.mark.parametrize(
    "term",
    ["待核验", "结果待核验", "任务结果待核验", "部分完成", "PARTIAL_SUCCESS", "partial_success"],
)
def test_pending_search_matches_only_the_unverified_cohort(term: str) -> None:
    assert TASK_STATE_LABELS["PARTIAL_SUCCESS"] == "待核验"
    clause = task_search_filter(term)
    assert clause is not None
    assert clause.compare(focus_clauses(datetime.now(UTC))["partial"])


@pytest.mark.parametrize("term", ["成功", "完成", "已完成", "SUCCESS", "success"])
def test_completed_search_does_not_also_match_partial_success(term: str) -> None:
    clause = task_search_filter(term)
    assert clause is not None
    assert clause.compare(center_state() == "SUCCESS")


def test_legacy_term_intersects_source_sequence_and_other_terms_before_paging() -> None:
    session = uuid4()
    filters = TaskFilters(live_session_id=session, sequence=0, state=TaskState.PARTIAL_SUCCESS)
    search = task_search_filter("部分完成 #abcd")
    assert search is not None
    sql = str(
        filters.query().where(search).compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )
    assert str(session) in sql
    assert "sequence_no" in sql
    assert "%%abcd%%" in sql
    assert "%%部分完成%%" not in sql
    assert sql.count("FROM jsonb_each") == 1
    assert "FOR UPDATE" not in sql
    contradictory = task_search_filter("待核验 已完成")
    assert contradictory is not None
    assert contradictory.compare(
        and_(center_state() == "PARTIAL_SUCCESS", center_state() == "SUCCESS")
    )


def test_missing_input_scenario_only_matches_runtime_fixture() -> None:
    clause = task_search_filter("输入缺失")
    assert clause is not None
    sql = str(
        select(Task.id).where(clause).compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )
    assert "runtime.fake" in sql
    assert "fake_mode" in sql
    assert "partial_success" in sql
    assert " LIKE " not in sql
    assert "prompt.test" not in sql


@pytest.mark.parametrize("term", ["已恢复", "历史失败，已恢复", "历史失败已恢复"])
def test_recovered_search_requires_replacement_not_just_a_matching_title(term: str) -> None:
    clause = task_search_filter(term)
    assert clause is not None
    query = select(Task.id).where(clause)
    expected = select(Task.id).where(recovered_failure_clause())
    assert str(query.compile(dialect=PG(), compile_kwargs={"literal_binds": True})) == str(
        expected.compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("“已恢复”", "已恢复"),
        ('"待核验"', "待核验"),
        ("“部分完成”", "部分完成"),
        ("“输入缺失”", "输入缺失"),
        ("直播已恢复", "直播已恢复"),
        ("完成复盘", "完成复盘"),
    ],
)
def test_ordinary_titles_and_quoted_status_names_are_searchable(query: str, name: str) -> None:
    clause = task_search_filter(query)
    assert clause is not None
    sql = str(
        select(Task.id).where(clause).compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )
    assert "finintel.contents.title" in sql
    assert "finintel.creators.name" in sql
    assert f"%%{name}%%" in sql
    assert "FROM jsonb_each" not in sql
