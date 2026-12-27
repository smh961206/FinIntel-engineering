"""任务排序键、空值、时间边界与兼容游标。实际跨页查询见 PG17 task_trace_checks。"""

import asyncio
import base64
import json
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import Task
from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.models import TaskSort
from finintel.runtime.states import TaskState
from finintel.runtime.task_filters import TaskFilters
from finintel.runtime.task_paging import (
    STATE_ORDER,
    SortValue,
    decode_cursor,
    encode_cursor,
    latest_attempt_times,
    task_page,
)

PG: type[Dialect] = postgresql.dialect
CREATED = datetime(2026, 1, 1, 16, 0, 0, 123456, tzinfo=UTC)
ID = UUID(int=9)


def _encode(payload: object) -> str:
    return (
        base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode())
        .decode()
        .rstrip("=")
    )


def test_legacy_cursor_is_unchanged_and_state_order_is_complete() -> None:
    token = _encode([CREATED.isoformat(), str(ID)])
    assert encode_cursor("created", CREATED, ID, None) == token
    assert decode_cursor("created", token) == (CREATED, ID, None)
    assert set(STATE_ORDER) == {item.value for item in TaskState}
    assert len(STATE_ORDER) == len(TaskState)
    with pytest.raises(InvalidTaskInput):
        decode_cursor("state", token)
    with pytest.raises(InvalidTaskInput):
        decode_cursor("created", encode_cursor("state", CREATED, ID, 1))


@pytest.mark.parametrize(
    ("sort", "value"),
    [
        ("cost", "NaN"),
        ("cost", "1e19"),
        ("cost", "0.000000001"),
        ("cost", 3.14),
        ("duration", -1),
        ("duration", True),
        ("duration", 2**63),
        ("state", 12),
        ("state", None),
        ("updated", "2026-01-01T00:00"),
        ("updated", "0001-01-01T00:00:00+08:00"),
    ],
)
def test_reject_invalid_key(sort: TaskSort, value: object) -> None:
    with pytest.raises(InvalidTaskInput):
        decode_cursor(sort, _encode(["v2", sort, value, CREATED.isoformat(), str(ID)]))


@pytest.mark.parametrize(
    ("sort", "value"),
    [
        ("updated", CREATED),
        ("state", 11),
        ("duration", 0),
        ("duration", None),
        ("cost", Decimal("1234567890123456.12345678")),
        ("cost", Decimal("-0.00000001")),
        ("cost", Decimal(0)),
        ("cost", None),
    ],
)
def test_page_uses_tie_breaker_nulls_last_and_exact_key(sort: TaskSort, value: SortValue) -> None:
    first = Task(created_at=CREATED, id=ID)
    second = Task(created_at=CREATED, id=UUID(int=7))
    result = Mock()
    result.all.return_value = [(first, value), (second, value)]
    session = Mock()
    session.execute = AsyncMock(return_value=result)
    query = TaskFilters(kind="live_segment.correct").query()
    cursor = encode_cursor(sort, CREATED, UUID(int=12), value)
    tasks, after = asyncio.run(task_page(session, query, sort, cursor, 1))
    assert tasks == [first]
    assert after
    assert decode_cursor(sort, after) == (CREATED, ID, value)
    with pytest.raises(InvalidTaskInput):
        decode_cursor("state" if sort != "state" else "cost", after)
    compiled = session.execute.await_args.args[0].compile(
        dialect=PG(), compile_kwargs={"literal_binds": True}
    )
    sql = " ".join(str(compiled).split())
    assert "history.deleted.task." in sql
    assert "tasks.kind = 'live_segment.correct'" in sql
    assert "tasks.id < " in sql
    assert "DESC NULLS LAST, finintel.tasks.created_at DESC, finintel.tasks.id DESC LIMIT 2" in sql
    if value is None:
        assert "IS NULL AND (finintel.tasks.created_at <" in sql
    if sort == "cost":
        assert "bool_and(" in sql
        assert "currency = 'CNY'" in sql
        assert "state NOT IN ('submitted', 'unknown')" in sql
        assert "real_supplier_spend" in sql
        assert "amount IS NOT NULL" in sql
        assert "GROUP BY" in sql
        assert "sum(" in sql
        assert "finintel.task_attempts.task_id IN (SELECT" in sql
        if isinstance(value, Decimal):
            statement = session.execute.await_args.args[0]
            bound = statement.compile(dialect=PG()).params
            assert any(isinstance(v, Decimal) and v == value for v in bound.values())
    else:
        assert "usage_ledger" not in sql
    if sort == "duration":
        assert sql.count("LEFT OUTER JOIN LATERAL") == 1
        assert "ORDER BY finintel.task_attempts.attempt_no DESC LIMIT 1" in sql
    else:
        assert "task_attempts" not in sql or sort == "cost"


def test_latest_attempt_time_is_batched_without_falling_back_to_older_attempts() -> None:
    session = Mock()
    session.execute = AsyncMock(return_value=[(ID, 3, None), (UUID(int=7), 2, 0)])
    got = asyncio.run(latest_attempt_times(session, [ID, UUID(int=7)]))
    assert got == {ID: (3, None), UUID(int=7): (2, 0)}
    session.execute.assert_awaited_once()
    compiled = session.execute.await_args.args[0].compile(dialect=PG())
    sql = " ".join(str(compiled).split())
    assert "DISTINCT ON (finintel.task_attempts.task_id)" in sql
    assert "ended_at >= finintel.task_attempts.started_at" in sql
    assert "floor(EXTRACT(epoch FROM" in sql
    assert "attempt_no DESC" in sql
