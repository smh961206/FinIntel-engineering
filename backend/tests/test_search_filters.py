"""列表全量搜索的结构化条件离线验证。"""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.collection.creator_api import creator_search_filter
from finintel.collection.creator_query import creator_query
from finintel.db.models import Task
from finintel.live_read import (
    _latest_run_query,
    _recorded_duration_query,
    live_search_filter,
    session_query,
)
from finintel.runtime.service import TaskRuntime, task_search_filter
from finintel.runtime.states import TaskState
from finintel.runtime.task_delivery import center_state
from finintel.search import like_pattern, search_terms

PG_DIALECT: type[Dialect] = postgresql.dialect


def postgres(query: Select[*tuple[Any, ...]]) -> str:
    return " ".join(
        str(query.compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})).split()
    )


def test_literal_terms_escape_like_wildcards_and_strip_short_id_marker() -> None:
    assert search_terms("  #abdcbabc  标题  ") == ("abdcbabc", "标题")
    assert search_terms("   ") == ()
    assert like_pattern("100%_完成\\") == "%100\\%\\_完成\\\\%"


def test_live_search_maps_displayed_status_platform_and_time_into_sql() -> None:
    latest = _latest_run_query()
    duration = _recorded_duration_query()
    clause = live_search_filter("B站 录制失败 2026/12/17 #abcd", latest, duration)
    assert clause is not None
    query = postgres(session_query(latest, duration).where(clause))
    assert "platform_accounts.platform = 'bilibili'" in query
    assert ".state = 'FAILED'" in query
    assert "timezone('Asia/Shanghai', finintel.live_sessions.detected_at)" in query
    assert "LIKE '%%abcd%%'" in query
    assert live_search_filter("   ", latest, duration) is None


def test_task_search_maps_localized_kind_platform_state_and_short_id() -> None:
    clause = task_search_filter("抖音 运行中 #abc")
    assert clause is not None
    query = postgres(select(Task).where(clause))
    assert "LIKE '%%douyin%%'" in query
    assert "finintel.tasks.state = 'RUNNING'" in query
    assert "LIKE '%%abc%%'" in query
    assert task_search_filter("  ") is None


def test_task_search_no_longer_exposes_retired_final_timeline_stage() -> None:
    clause = task_search_filter("最终时间轴")
    assert clause is not None
    sql = postgres(select(Task).where(clause))
    assert "'PT-004'" not in sql
    assert "'live.final_timeline'" not in sql
    summary = task_search_filter("下播整场总结")
    assert summary is not None
    assert "'live.summary'" in postgres(select(Task).where(summary))


def test_creator_search_keeps_account_exists_correlated_to_creator() -> None:
    clause = creator_search_filter("B站 财经")
    assert clause is not None
    query = postgres(creator_query().where(clause))
    assert "EXISTS (SELECT finintel.platform_accounts.id FROM finintel.platform_accounts" in query
    assert "finintel.platform_accounts.creator_id = finintel.creators.id" in query
    assert "finintel.platform_accounts.platform = 'bilibili'" in query
    assert "LIKE '%%财经%%'" in query
    assert creator_search_filter("") is None


def test_task_search_matches_content_creator_and_live_platform_by_id_sets() -> None:
    clause = task_search_filter("海风 校对 B站")
    assert clause is not None
    query = postgres(select(Task).where(clause))
    assert query.count("finintel.tasks.content_id IN (SELECT finintel.contents.id FROM") == 3
    assert "finintel.contents.id = finintel.tasks.content_id" not in query
    assert "finintel.creators.name" in query
    assert "finintel.live_sessions.platform_title" in query
    assert "finintel.tasks.kind = 'live_segment.correct'" in query
    assert "finintel.platform_accounts.platform = 'bilibili'" in query


def _page_statement(execute: AsyncMock) -> Select[Any]:
    # 事务设置和总数查询独立执行，筛选条件必须落在真正的分页语句上。
    (page,) = [
        stmt
        for call in execute.await_args_list
        if isinstance(stmt := call.args[0], Select) and "LIMIT 26" in postgres(stmt)
    ]
    return page


def test_task_list_applies_search_before_pagination() -> None:
    runtime = TaskRuntime(Mock(), limits=Mock())
    with patch("finintel.runtime.service.UnitOfWork") as unit:
        uow = unit.return_value.__aenter__.return_value
        uow.session.connection = AsyncMock()
        result = Mock()
        result.scalar_one.return_value = 0
        result.scalars.return_value.all.return_value = []
        uow.session.execute = AsyncMock(return_value=result)
        uow.commit = AsyncMock()
        assert asyncio.run(runtime.list_tasks(q="直播逐字稿校对 海风", limit=25)) == ([], None, 0)
        query = postgres(_page_statement(uow.session.execute))
        assert "finintel.tasks.kind = 'live_segment.correct'" in query
        assert "海风" in query
        assert "LIMIT 26" in query


def test_task_list_filters_by_state_and_kind_groups() -> None:
    runtime = TaskRuntime(Mock(), limits=Mock())
    with patch("finintel.runtime.service.UnitOfWork") as unit:
        uow = unit.return_value.__aenter__.return_value
        uow.session.connection = AsyncMock()
        result = Mock()
        result.scalar_one.return_value = 0
        result.scalars.return_value.all.return_value = []
        uow.session.execute = AsyncMock(return_value=result)
        uow.commit = AsyncMock()
        assert asyncio.run(
            runtime.list_tasks(
                states=[TaskState.FAILED, TaskState.PARTIAL_SUCCESS],
                kinds=["live_segment.correct", "live_segment.asr"],
                limit=25,
            )
        ) == ([], None, 0)
        statement = _page_statement(uow.session.execute)
        expected = center_state().in_(["FAILED", "PARTIAL_SUCCESS"])
        assert statement.whereclause is not None
        assert any(expected.compare(term) for term in statement.whereclause.get_children())
        query = postgres(statement)
        assert (
            "THEN 'SUCCESS' ELSE finintel.tasks.state END IN ('FAILED', 'PARTIAL_SUCCESS')" in query
        )
        assert "finintel.tasks.state IN ('FAILED', 'PARTIAL_SUCCESS')" not in query
        assert "finintel.tasks.kind IN ('live_segment.correct', 'live_segment.asr')" in query


def test_task_list_filters_by_session_sequence() -> None:
    runtime = TaskRuntime(Mock(), limits=Mock())
    with patch("finintel.runtime.service.UnitOfWork") as unit:
        uow = unit.return_value.__aenter__.return_value
        uow.session.connection = AsyncMock()
        uow.session.scalar = AsyncMock(return_value="00000000-0000-4000-8000-000000000333")
        result = Mock()
        result.scalar_one.return_value = 0
        result.scalars.return_value.all.return_value = []
        uow.session.execute = AsyncMock(return_value=result)
        uow.commit = AsyncMock()
        session_id = UUID("00000000-0000-4000-8000-000000000222")
        assert asyncio.run(
            runtime.list_tasks(live_session_id=session_id, sequence=12, limit=25)
        ) == ([], None, 0)
        query = postgres(_page_statement(uow.session.execute))
        assert "sequence_no" in query
        assert "live_segment.asr" in query
        assert "transcript.reading_layout" in query
