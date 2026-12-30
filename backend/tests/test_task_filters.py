"""任务摘要、可见范围和高级筛选的离线契约检查。"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Select, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import Task
from finintel.runtime.api import build_task_router, install_runtime_exception_handlers
from finintel.runtime.models import TaskSummary
from finintel.runtime.service import TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.task_filters import TaskFilters, focus_clauses
from finintel.runtime.task_paging import encode_cursor

PG: type[Dialect] = postgresql.dialect
SUMMARY = TaskSummary(active=9, waiting=4, attention=2, partial=1, completed_today=3)


def _sql(query: Select[*tuple[Any, ...]]) -> str:
    return " ".join(
        str(query.compile(dialect=PG(), compile_kwargs={"literal_binds": True})).split()
    )


def _app(service: TaskRuntime) -> FastAPI:
    async def allow() -> None:
        pass

    app = FastAPI()
    install_runtime_exception_handlers(app)
    app.include_router(build_task_router(service, require_session=allow, require_csrf=allow))
    return app


def test_focused_http_contract_guards_dates_and_duplicate_scope() -> None:
    runtime = Mock(spec=TaskRuntime)
    query = AsyncMock(return_value=([], None, 0, None))
    runtime.query_tasks = query
    app = _app(runtime)

    async def fetch() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            legacy = await client.get("/tasks")
            assert legacy.json() == {"items": [], "next_cursor": None, "total_count": 0}
            query.return_value = ([], None, 2, SUMMARY)
            account, prompt, glossary = uuid4(), uuid4(), uuid4()
            page = await client.get(
                "/tasks",
                params={
                    "include_summary": True,
                    "sort": "duration",
                    "focus": "attention",
                    "platform": "douyin",
                    "account_id": str(account),
                    "model_id": "exact-model",
                    "prompt_version_id": str(prompt),
                    "glossary_version_id": str(glossary),
                    "billing_state": "unknown",
                    "created_from": "2026-01-01T00:00:00+08:00",
                    "created_before": "2026-01-01T16:00:00Z",
                },
            )
            assert page.status_code == 200
            assert page.json()["summary"] == SUMMARY.model_dump()
            assert page.json()["total_count"] == 2
            assert page.json()["sort"] == "duration"
            assert query.await_args is not None
            assert query.await_args.args[0] == TaskFilters(
                include_summary=True,
                sort="duration",
                focus="attention",
                platform="douyin",
                account_id=account,
                model_id="exact-model",
                prompt_version_id=prompt,
                glossary_version_id=glossary,
                billing_state="unknown",
                created_from=datetime(2025, 12, 31, 16, tzinfo=UTC),
                created_before=datetime(2026, 1, 1, 16, tzinfo=UTC),
            )
            for invalid in (
                "created_from=0",
                "created_from=0001-01-01T00:00:00%2B08:00",
                "created_before=9999-12-31T23:59:59-08:00",
                "created_from=2026-01-01T00:00:00",
                "created_from=2026-01-01T00:00:00Z&created_before=2026-01-01T00:00:00Z",
                "created_from=2026-01-02T00:00:00Z&created_before=2026-01-01T00:00:00Z",
                "platform=other",
                "sort=amount",
                "prompt_usage=review",
                f"prompt_usage=other&prompt_version_id={prompt}",
                f"prompt_usage=review&prompt_usage=production&prompt_version_id={prompt}",
                "sort=cost&sort=state",
                "focus=error",
                "billing_state=paid",
                "model_id=%20",
                "model_id=%00",
                "account_id=bad",
                "sequence=1",
                f"live_session_id={uuid4()}&sequence=2147483648",
                "focus=partial&focus=attention",
                f"account_id={account}&account_id={uuid4()}",
            ):
                response = await client.get("/tasks?" + invalid)
                assert response.status_code == 422, invalid
            assert query.await_count == 2
            for usage in ("production", "review"):
                result = await client.get(
                    "/tasks", params={"prompt_version_id": str(prompt), "prompt_usage": usage}
                )
                assert result.status_code == 200
                assert result.json()["prompt_usage"] == usage
                assert result.json()["prompt_version_id"] == str(prompt)
                assert query.await_args.args[0].prompt_usage == usage

    asyncio.run(fetch())


def test_filters_share_visible_scope_and_one_registered_run() -> None:
    account, live, prompt, glossary = uuid4(), uuid4(), uuid4(), uuid4()
    filters = TaskFilters(
        account_id=account,
        live_session_id=live,
        platform="douyin",
        model_id="abc",
        billing_state="settled",
        prompt_version_id=prompt,
        glossary_version_id=glossary,
    )
    compiled = filters.query().compile(dialect=PG())
    sql = " ".join(str(compiled).split())
    values = list((compiled.params or {}).values())
    assert "history.deleted.task." in values
    assert "finintel.live_sessions.content_id = finintel.tasks.content_id" in sql
    assert "finintel.live_sessions.id AS TEXT" in sql
    assert "finintel.platform_accounts.id = finintel.live_sessions.account_id" in sql
    assert all(value in values for value in (account, live, prompt, "abc", "settled", "douyin"))
    assert [str(glossary)] in values
    assert "semantic_inputs" in values
    assert "glossary_versions" in values
    assert "finintel.task_attempts.task_id = finintel.tasks.id" in sql
    assert "finintel.agent_prompt_versions.agent_run_id = finintel.agent_runs.id" in sql
    assert "finintel.usage_ledger.reservation_id = finintel.usage_reservations.id" in sql
    assert "real_supplier_spend" in values
    assert "simulated" in values
    assert "fake" in values
    assert sql.count("JOIN finintel.agent_runs") == 1
    assert "JOIN finintel.usage_ledger" not in sql
    plain = _sql(TaskFilters().query())
    assert "agent_runs" not in plain
    assert "live_sessions" not in plain


def test_filters_distinguish_retries_and_beijing_day_boundary() -> None:
    at = datetime(2026, 12, 31, 16, tzinfo=UTC)
    for instant, start, end in (
        (at - timedelta(microseconds=1), "2026-12-31", "2027-01-01"),
        (at, "2027-01-01", "2027-01-02"),
    ):
        today = _sql(select(Task.id).where(focus_clauses(instant)["completed_today"]))
        assert "tasks.state = 'SUCCESS'" in today
        assert f"tasks.updated_at >= '{start} 00:00:00+08:00'" in today
        assert f"tasks.updated_at < '{end} 00:00:00+08:00'" in today
    attention = _sql(select(Task.id).where(focus_clauses(at)["attention"]))
    assert (
        "tasks.state = 'RETRY_WAITING' AND "
        "finintel.tasks.control_reason = 'unknown_external_side_effect'" in attention
    )
    assert "tasks.state IN ('WAITING_BUDGET', 'WAITING_AUTH')" in attention
    assert "tasks.state = 'FAILED'" in attention
    assert "tasks_1.created_at > finintel.tasks.created_at" in attention


@pytest.mark.parametrize("include_summary", [False, True])
def test_task_list_aggregates_before_cursor_and_uses_one_read_only_snapshot(
    *, include_summary: bool
) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    runtime = TaskRuntime(Mock(), limits=Mock())
    filters = TaskFilters(
        kind="live_segment.asr",
        states=[TaskState.WAITING_AUTH],
        q="海风",
        focus="attention",
        include_summary=include_summary,
        created_from=start,
        created_before=start + timedelta(days=1),
    )
    cursor = encode_cursor("created", start + timedelta(hours=2), UUID(int=900), None)
    with patch("finintel.runtime.service.UnitOfWork") as unit:
        uow = unit.return_value.__aenter__.return_value
        uow.session.connection = AsyncMock()
        aggregate, result = Mock(), Mock()
        aggregate.mappings.return_value.one.return_value = {"total": 19, **SUMMARY.model_dump()}
        aggregate.scalar_one.return_value = 2
        result.scalars.return_value.all.return_value = []
        uow.session.execute = AsyncMock(side_effect=[None, result, aggregate])
        uow.commit = AsyncMock()
        rows, after, total, summary = asyncio.run(
            runtime.query_tasks(filters, limit=1, cursor=cursor)
        )
        assert (rows, after, total) == ([], None, 2)
        assert summary == (SUMMARY if include_summary else None)
        uow.session.connection.assert_awaited_once_with(
            execution_options={
                "isolation_level": "REPEATABLE READ",
                "postgresql_readonly": True,
            }
        )
        local, page_call, count_call = uow.session.execute.await_args_list
        assert str(local.args[0]) == "SET LOCAL jit = off"
        count, page = _sql(count_call.args[0]), _sql(page_call.args[0])
        for sql in count, page:
            assert "history.deleted.task." in sql
            assert "finintel.tasks.state IN ('WAITING_AUTH')" in sql
            assert "海风" in sql
            assert "finintel.tasks.kind = 'live_segment.asr'" in sql
            assert "tasks.created_at >= '2026-01-01 00:00:00+00:00'" in sql
            assert "tasks.created_at < '2026-01-02 00:00:00+00:00'" in sql
        assert count.count("FILTER (WHERE") == (16 if include_summary else 0)
        assert ("AS manually_closed" in count) is include_summary
        # PG 方言把单行报告快照的 OFFSET 0 渲染为 LIMIT ALL OFFSET 0。
        # 只允许这处无截断的投影，计数仍不得带分页。
        unpaged = count.replace("AS coverage LIMIT ALL OFFSET 0) AS", "AS coverage) AS")
        assert "LIMIT" not in unpaged
        assert "OFFSET" not in unpaged
        assert "02:00:00" not in count
        assert "LIMIT 2" in page
        assert "02:00:00" in page
        assert "unknown_external_side_effect" in page
