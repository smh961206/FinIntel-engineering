"""M1-04、M1-07 进度与正式读取必须判断同一份冻结快照。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.timeline.progress import _current_summary, read_progress
from finintel.timeline.summary_view import published_summary
from test_summary_delivery import _legacy_report


@pytest.mark.parametrize("state", ["SUCCESS", "PARTIAL_SUCCESS"])
@pytest.mark.parametrize(
    "damage",
    [
        "none",
        "open_tail",
        "missing",
        "bps",
        "gaps",
        "lines",
        "foreign",
        "simulated",
        "empty",
        "version",
        "view_simulated",
        "bps_string",
        "snapshot_string",
        "negative_rate",
        "same_wrong_rate",
        "too_long",
        "gap_backwards",
        "gap_negative",
        "citation_backwards",
    ],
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
    elif damage == "version":
        view["version"] = "  \n"
    elif damage == "view_simulated":
        view["simulated"] = "false"
    elif damage == "bps_string":
        view["transcribed_bps"] = str(view["transcribed_bps"])
    elif damage == "snapshot_string":
        payload["coverage"]["transcribed_bps"] = str(view["transcribed_bps"])
    elif damage in ("negative_rate", "same_wrong_rate"):
        rate = -1 if damage == "negative_rate" else 10000
        view["transcribed_bps"] = payload["coverage"]["transcribed_bps"] = rate
    elif damage == "too_long":
        payload["coverage"]["transcribed_ms"] = payload["coverage"]["duration_ms"] + 1
    elif damage in ("gap_backwards", "gap_negative", "open_tail"):
        for source in (view, payload["coverage"]):
            if damage == "open_tail":
                source["gaps"][0]["end_ms"] = None
                source["transcribed_bps"] = None
            elif damage == "gap_negative":
                source["gaps"][0]["start_ms"] = -1
            else:
                source["gaps"][0]["end_ms"] = 1
        if damage == "open_tail":
            payload["coverage"]["duration_ms"] = None
    elif damage == "citation_backwards":
        view["citations"][0]["end_ms"] = payload["coverage"]["lines"][0]["end_ms"] = 0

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
    if damage in ("none", "open_tail"):
        assert published_summary(payload).task_id == task
        assert progress.summary_state == "READY"
    else:
        with pytest.raises(
            ValueError, match=r"正文|Coverage|冻结逐字稿|正式发布|覆盖率|缺口|版本|引用"
        ):
            published_summary(payload)
        assert progress.summary_state == "UNAVAILABLE"
    query = db.execute.await_args_list[1].args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "'coverage'" in sql
    assert "current_version_id" in sql
    assert "result_version_ids" in sql


def test_progress_query_matches_frozen_inputs_to_the_publishing_task() -> None:
    db = AsyncMock()
    db.execute.return_value = MagicMock()
    db.execute.return_value.first.return_value = None
    session = uuid4()
    assert asyncio.run(_current_summary(db, session, uuid4(), uuid4())) is None
    dialect: type[Dialect] = postgresql.dialect
    sql = str(
        db.execute.await_args.args[0].compile(
            dialect=dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "semantic_inputs" in sql
    assert "document_versions.input_hash =" in sql
    assert "'digest'" in sql
    assert "'session_id'" in sql
    assert str(session) in sql


@pytest.mark.parametrize(
    ("field", "bad"),
    [("version", " "), ("simulated", 0), ("transcribed_bps", True), ("transcribed_bps", 10001)],
)
def test_compact_notification_checks_the_same_view_fields(field: str, bad: object) -> None:
    payload = _legacy_report()
    view = payload["view"]
    compact = {"view": view, "task_id": payload["task_id"]}
    assert published_summary(compact) == published_summary(payload)
    view[field] = bad
    for source in (compact, payload):
        with pytest.raises(ValueError, match=r"正文|正式发布|覆盖率"):
            published_summary(source)
