"""同请求的直播阶段状态复用，使用合成事务和查询结果。"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from sqlalchemy.dialects.postgresql.psycopg import PGDialectAsync_psycopg
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction

from finintel.live_health import stage_overview
from finintel.timeline.progress import SummarySnapshot, _summary_task

PG_DIALECT: type[Dialect] = PGDialectAsync_psycopg

SESSION, CONTENT, KEY, OTHER = (UUID(int=i) for i in (1, 2, 3, 4))


def _db() -> MagicMock:
    db = MagicMock(spec=AsyncSession)
    db.get_transaction.return_value = MagicMock(spec=AsyncSessionTransaction, is_active=True)
    db.execute = AsyncMock()
    return db


def _active() -> MagicMock:
    result = MagicMock()
    result.first.return_value = None
    return result


def _checks(db: MagicMock) -> int:
    total = 0
    for call in db.execute.await_args_list:
        sql = str(call.args[0].compile(dialect=PG_DIALECT()))
        total += sql.count("FROM finintel.tasks AS delivery_owner")
    return total


@pytest.mark.parametrize(
    ("state", "expected"),
    [("RECOVERED", "SUCCESS"), ("RECONCILING", "RETRY_WAITING"), ("PARTIAL_SUCCESS", "FAILED")],
)
def test_stage_and_progress_use_one_verification(state: str, expected: str) -> None:
    db = _db()
    now = datetime.now(UTC)
    db.execute.side_effect = [
        [
            ("live.summary", state, KEY, now, 7, None, {}, 1),
            ("live.summary", "SUCCESS", OTHER, now, 1, None, None, 1),
        ],
        _active(),
        [(OTHER, 1, None, "overview"), (KEY, 7, None, "chapters")],
    ]
    states: dict[UUID, tuple[int, str]] = {}
    asyncio.run(stage_overview(db, CONTENT, summary_states=states))
    snapshot = SummarySnapshot(SESSION, CONTENT, db.get_transaction(), states)
    latest = asyncio.run(_summary_task(db, CONTENT, session=SESSION, snapshot=snapshot))
    assert latest is not None
    assert latest[1] == expected
    assert latest[0] == (OTHER if state == "RECOVERED" else KEY)
    assert _checks(db) == 1


@pytest.mark.parametrize(
    "change",
    ["missing", "new_task", "replaced", "revision", "session", "content", "tx", "inactive"],
)
def test_incomplete_or_stale_evidence_never_suppresses_errors(change: str) -> None:
    db = _db()
    snapshot = SummarySnapshot(
        OTHER if change == "session" else SESSION,
        OTHER if change == "content" else CONTENT,
        db.get_transaction(),
        {KEY: (7, "SUCCESS")},
    )
    if change == "inactive":
        db.get_transaction.return_value.is_active = False
    if change == "tx":
        db.get_transaction.return_value = MagicMock(spec=AsyncSessionTransaction, is_active=True)
    rows = [(KEY, 7, None, "published")]
    if change == "replaced":
        rows = [(OTHER, 7, None, "published")]
    if change == "revision":
        rows = [(KEY, 8, None, "published")]
    if change == "new_task":
        rows.append((OTHER, 1, None, "chapters"))
    if change == "missing":
        rows = []
    results: list[object] = [_active()]
    if change not in ("session", "content", "tx", "inactive"):
        results.append(rows)
    results.append([(KEY, "FAILED", "INVALID_ANALYSIS", "chapters")])
    db.execute.side_effect = results
    latest = asyncio.run(_summary_task(db, CONTENT, session=SESSION, snapshot=snapshot))
    assert latest == (KEY, "FAILED", "INVALID_ANALYSIS", "chapters")
    assert _checks(db) == 1


def test_active_task_still_precedes_cached_published_summary() -> None:
    db = _db()
    snapshot = SummarySnapshot(SESSION, CONTENT, db.get_transaction(), {KEY: (1, "SUCCESS")})
    active = (OTHER, "RUNNING", None, "chapters")
    db.execute.return_value = _active()
    db.execute.return_value.first.return_value = active
    assert asyncio.run(_summary_task(db, CONTENT, session=SESSION, snapshot=snapshot)) == active
    db.execute.assert_awaited_once()
    assert _checks(db) == 0


def test_closed_detail_reuses_state_but_never_an_old_report() -> None:
    from test_recording_read import DETECTED, api, row

    client, db = api()
    detail = MagicMock()
    detail.mappings.return_value = [
        dict(
            row(1),
            content_id=CONTENT,
            session_state="CLOSED",
            ended_at=DETECTED + timedelta(hours=1),
        )
    ]
    db.get_transaction.return_value = MagicMock(spec=AsyncSessionTransaction, is_active=True)
    # 任务修订未变，当前报告已不再指向它。必须单独检查报告，不能由交付态推定 READY。
    db.execute.side_effect = [
        detail,
        [("live.summary", "SUCCESS", KEY, DETECTED, 8, None, None, 1)],
        [],
        _active(),
        [(KEY, 8, None, "published")],
        _active(),
    ]
    response = client.get(f"/live-sessions/{SESSION}")
    assert response.status_code == 200
    assert response.json()["analysis_progress"]["summary_state"] == "UNAVAILABLE"
    db.connection.assert_awaited_once_with(
        execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
    )
    assert _checks(db) == 1
    report = str(db.execute.await_args.args[0].compile(dialect=PG_DIALECT()))
    assert "current_version_id" in report
    assert "document_versions.input_hash" in report


@pytest.mark.parametrize(("size", "issues"), [(1, False), (4096, False), (4096, True)])
def test_long_session_keeps_constant_statement_count(size: int, *, issues: bool) -> None:
    """按阶段、活跃、版本各一次；校对错误最多增加一次集合定位。"""
    db = _db()
    now = datetime.now(UTC)
    rows = [
        (
            "live_segment.correct",
            "FAILED" if issues else "SUCCESS",
            UUID(int=100 + i),
            now,
            1,
            None,
            {"semantic_inputs": {"segment_id": str(UUID(int=5000 + i))}} if issues else None,
            1,
        )
        for i in range(size)
    ]
    rows.append(("live.summary", "SUCCESS", KEY, now, 2, None, None, 1))
    db.execute.side_effect = [
        rows,
        *([[]] if issues else []),
        _active(),
        [(KEY, 2, None, "published")],
    ]
    states: dict[UUID, tuple[int, str]] = {}
    _, tasks = asyncio.run(stage_overview(db, CONTENT, summary_states=states))
    assert len(tasks) == size + 1
    assert states == {KEY: (2, "SUCCESS")}
    snapshot = SummarySnapshot(SESSION, CONTENT, db.get_transaction(), states)
    assert asyncio.run(_summary_task(db, CONTENT, session=SESSION, snapshot=snapshot)) == (
        KEY,
        "SUCCESS",
        None,
        "published",
    )
    assert db.execute.await_count == 3 + int(issues)
    assert _checks(db) == 1


def test_new_revision_of_same_task_rechecks_delivery_and_frozen_report() -> None:
    from finintel.timeline.progress import read_progress
    from test_analysis_progress_status import _published_row

    db = _db()
    old = SummarySnapshot(SESSION, CONTENT, db.get_transaction(), {KEY: (1, "FAILED")})
    published = MagicMock()
    published.first.return_value = _published_row(KEY, False, SESSION, CONTENT)
    db.execute.side_effect = [
        [],
        _active(),
        [(KEY, 2, None, "published")],
        [(KEY, "SUCCESS", None, "published")],
        published,
    ]
    db.scalar.return_value = KEY
    result = asyncio.run(read_progress(db, SESSION, CONTENT, snapshot=old))
    assert result.summary_state == "READY"
    assert result.task_id == KEY
    assert old.states[KEY] == (1, "FAILED")
    assert _checks(db) == 1
    assert db.execute.await_count == 5
