"""离线路由回归。捕获实际 ORM 查询，不连接数据库或外部服务。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ClauseElement

from finintel.runtime.api import build_task_router, install_runtime_exception_handlers
from finintel.runtime.service import TaskRuntime

PG: type[Dialect] = dialect
TASK, OTHER = UUID(int=11), UUID(int=22)
READS = (
    "",
    "/attempts",
    *(f"/trace?section={s}" for s in ("timeline", "relations", "calls", "versions", "slice")),
)


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=PG(), compile_kwargs={"literal_binds": True}))


def _request(db: MagicMock, path: str, *, authorized: bool = True) -> Response:
    db.begin = AsyncMock()
    database = MagicMock()
    database.session_factory.return_value = db
    database.session.return_value.__aenter__.return_value = db
    runtime = TaskRuntime(database, limits=MagicMock())

    async def authenticate() -> None:
        if not authorized:
            raise HTTPException(401)

    app = FastAPI()
    install_runtime_exception_handlers(app)
    app.include_router(
        build_task_router(runtime, require_session=authenticate, require_csrf=authenticate)
    )

    async def get() -> Response:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get(f"/tasks/{TASK}{path}")

    return asyncio.run(get())


@pytest.mark.parametrize("path", READS)
def test_revoked_then_hidden_task_never_loads_related_data(path: str) -> None:
    db = MagicMock(spec=AsyncSession)
    db.scalar.return_value = None
    assert _request(db, path, authorized=False).status_code == 401
    db.connection.assert_not_awaited()
    db.scalar.assert_not_awaited()

    response = _request(db, path)
    assert response.status_code == 404
    assert response.json()["code"] == "TASK_NOT_FOUND"
    db.connection.assert_awaited_once_with(
        execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
    )
    db.scalar.assert_awaited_once()
    sql = _sql(db.scalar.await_args.args[0])
    assert f"tasks.id = '{TASK}'" in sql
    assert "NOT (EXISTS" in sql
    assert "history.deleted.task." in sql
    db.execute.assert_not_awaited()
    db.get.assert_not_awaited()


@pytest.mark.parametrize("section", ["attempts", "calls", "versions"])
def test_stale_cursor_cannot_replace_task_in_total_or_page(section: str) -> None:
    db = MagicMock(spec=AsyncSession)
    db.scalar.return_value = TASK if section == "attempts" else "SUCCESS"
    count, page = MagicMock(), MagicMock()
    count.scalar_one.return_value = 0
    page.scalars.return_value.all.return_value = []
    page.all.return_value = []
    # 空页最多附带用量、供应商尝试和提示词快照三次只读查询。
    db.execute.side_effect = [count, page, (), (), ()]
    path = (
        "/attempts?cursor=9"
        if section == "attempts"
        else f"/trace?section={section}&cursor=2026-01-01T00:00:00Z%7C{OTHER}"
    )
    response = _request(db, path)
    assert response.status_code == 200
    assert response.json() == {"items": [], "total_count": 0, "next_cursor": None}
    total, rows = (_sql(call.args[0]) for call in db.execute.await_args_list[:2])
    for sql in (total, rows):
        if section == "calls":
            assert f"task_attempts.task_id IN ('{TASK}')" in sql
            assert "agent_runs.task_attempt_id = finintel.task_attempts.id" in sql
        else:
            assert f"task_attempts.task_id = '{TASK}'" in sql
    cursor = "attempt_no < 9" if section == "attempts" else str(OTHER)
    assert cursor not in total
    assert cursor in rows
