"""M1-04、M1-07 进度与正式读取必须判断同一份冻结快照。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.timeline.progress import read_progress
from finintel.timeline.summary_view import published_summary
from test_summary_delivery import _legacy_report


@pytest.mark.parametrize("state", ["SUCCESS", "PARTIAL_SUCCESS"])
@pytest.mark.parametrize(
    "damage", ["none", "missing", "bps", "gaps", "lines", "foreign", "simulated", "empty"]
)
def test_progress_requires_readable_snapshot(state: str, damage: str) -> None:
    payload = _legacy_report()
    view = payload["view"]
    session, content = UUID(view["session_id"]), UUID(view["content_id"])
    task = UUID(payload["task_id"])
    if damage == "missing":
        del payload["coverage"]
    elif damage == "bps":
        payload["coverage"]["transcribed_bps"] = 10000
    elif damage == "gaps":
        payload["coverage"]["gaps"] = []
    elif damage == "lines":
        payload["coverage"]["lines"] = []
    elif damage == "foreign":
        payload["coverage"]["session_id"] = str(uuid4())
    elif damage == "simulated":
        payload["simulated"] = "false"
    elif damage == "empty":
        view["sections"] = []

    # 模拟 PostgreSQL 从同一版本提取 JSONB 字段，缺键返回 NULL。
    db = AsyncMock()
    result = MagicMock()
    result.first.return_value = (view, payload.get("coverage"), payload["simulated"])
    db.execute.side_effect = [[], result]
    with patch(
        "finintel.timeline.progress._summary_task",
        AsyncMock(return_value=(task, state, None, "published")),
    ):
        progress = asyncio.run(read_progress(db, session, content))
    if damage == "none":
        assert published_summary(payload).task_id == task
        assert progress.summary_state == "READY"
    else:
        with pytest.raises(ValueError, match=r"正文|Coverage|冻结逐字稿|正式发布"):
            published_summary(payload)
        assert progress.summary_state == "UNAVAILABLE"
    query = db.execute.await_args_list[1].args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "'coverage'" in sql
    assert "current_version_id" in sql
    assert "result_version_ids" in sql
