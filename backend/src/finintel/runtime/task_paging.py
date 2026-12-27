"""任务列表按可见范围排序。仅为所选排序构造额外关联，游标不改变统计口径。"""

import base64
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Select,
    and_,
    case,
    cast,
    extract,
    func,
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Task, TaskAttempt
from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.models import TaskSort
from finintel.runtime.task_context import task_charge_entries
from finintel.runtime.task_delivery import center_state

STATE_ORDER = (
    "FAILED",
    "WAITING_AUTH",
    "WAITING_BUDGET",
    "RETRY_WAITING",
    "RUNNING",
    "QUEUED",
    "PENDING",
    "WAITING_DEPENDENCY",
    "PARTIAL_SUCCESS",
    "SUCCESS",
    "CANCELLED",
)
type SortValue = datetime | Decimal | int | None


def _time(value: object) -> datetime:
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.astimezone(UTC)
    raise ValueError("无效游标时间")


def encode_cursor(sort: TaskSort, created: datetime, task: UUID, key: SortValue) -> str:
    # 默认排序继续生成旧版双字段游标。金额不经浮点，空值单独编码。
    payload: list[object] = [created.astimezone(UTC).isoformat(), str(task)]
    if sort != "created":
        if isinstance(key, datetime):
            value: object = key.astimezone(UTC).isoformat()
        elif isinstance(key, Decimal):
            value = format(key, "f")
        else:
            value = key
        payload = ["v2", sort, value, *payload]
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(sort: TaskSort, cursor: str) -> tuple[datetime, UUID, SortValue]:
    try:
        if len(cursor) > 512:
            raise ValueError
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if not isinstance(data, list) or len(data) != (2 if sort == "created" else 5):
            raise ValueError
        created, task_id = data[-2:]
        if not isinstance(task_id, str):
            raise ValueError
        key: SortValue = None
        if sort != "created":
            if data[:2] != ["v2", sort]:
                raise ValueError
            raw = data[2]
            if sort == "updated":
                key = _time(raw)
            elif sort == "state":
                if type(raw) is not int or not 1 <= raw <= len(STATE_ORDER):
                    raise ValueError
                key = raw
            elif sort == "duration" and raw is not None:
                if type(raw) is not int or not 0 <= raw < 2**63:
                    raise ValueError
                key = raw
            elif sort == "cost" and raw is not None:
                if not isinstance(raw, str) or not re.fullmatch(
                    r"-?[0-9]{1,40}(?:\.[0-9]{1,8})?", raw
                ):
                    raise ValueError
                key = Decimal(raw)
        return _time(created), UUID(task_id), key
    except (TypeError, ValueError, OverflowError) as exc:
        raise InvalidTaskInput("任务分页位置无效，请从首页重新读取。") from exc


def _duration_ms() -> ColumnElement[int]:
    # 和详情 _attempt_dto 相同。取最近一次，未完成时不能回退到上一次成功。
    seconds = extract("epoch", TaskAttempt.ended_at - TaskAttempt.started_at)
    return case(
        (
            TaskAttempt.ended_at >= TaskAttempt.started_at,
            cast(func.floor(seconds * 1000), BigInteger),
        )
    )


async def latest_attempt_times(
    session: AsyncSession, ids: list[UUID]
) -> dict[UUID, tuple[int, int | None]]:
    if not ids:
        return {}
    rows = await session.execute(
        select(TaskAttempt.task_id, TaskAttempt.attempt_no, _duration_ms())
        .where(TaskAttempt.task_id.in_(ids))
        .ext(distinct_on(TaskAttempt.task_id))
        .order_by(TaskAttempt.task_id, TaskAttempt.attempt_no.desc())
    )
    return {task_id: (number, ms) for task_id, number, ms in rows}


def _cost_order(query: Select[Task]) -> tuple[Select[Task], ColumnElement[Any]]:
    # 同一任务有多次尝试及多笔调整。筛选后的任务集合先聚合账本，再按任务回连。
    scope = query.with_only_columns(Task.id).cte()
    charges = task_charge_entries(select(scope.c.id)).c
    comparable = func.bool_and(
        and_(
            charges.currency == "CNY",
            charges.state.not_in(("submitted", "unknown")),
            charges.amount.is_not(None),
        )
    )
    amounts = (
        select(charges.task_id, case((comparable, func.sum(charges.amount))).label("amount"))
        .group_by(charges.task_id)
        .subquery()
    )
    scoped = select(Task).join(scope, scope.c.id == Task.id)
    return scoped.outerjoin(amounts, amounts.c.task_id == Task.id), amounts.c.amount


def _order_key(query: Select[Task], sort: TaskSort) -> tuple[Select[Task], ColumnElement[Any]]:
    if sort == "updated":
        return query, Task.updated_at.expression
    if sort == "state":
        ranks = {name: index for index, name in enumerate(reversed(STATE_ORDER), start=1)}
        state = (
            Task.state
            if query.get_execution_options().get("raw_task_state_order")
            else center_state()
        )
        return query, case(ranks, value=state)
    if sort == "cost":
        return _cost_order(query)
    if sort == "duration":
        latest = (
            select(_duration_ms().label("ms"))
            .where(TaskAttempt.task_id == Task.id)
            .order_by(TaskAttempt.attempt_no.desc())
            .limit(1)
            .correlate(Task)
            .lateral()
        )
        return query.outerjoin(latest, true()), latest.c.ms
    return query, Task.created_at.expression


async def task_page(
    session: AsyncSession, query: Select[Task], sort: TaskSort, cursor: str | None, limit: int
) -> tuple[list[Task], str | None]:
    query, key = _order_key(query, sort)
    if cursor is not None:
        created, task_id, value = decode_cursor(sort, cursor)
        tie = or_(Task.created_at < created, and_(Task.created_at == created, Task.id < task_id))
        if sort == "created":
            query = query.where(tie)
        elif value is None:
            query = query.where(key.is_(None), tie)
        else:
            query = query.where(or_(key < value, key.is_(None), and_(key == value, tie)))

    trailing = (Task.created_at.desc(), Task.id.desc())
    last_key: SortValue = None
    if sort == "created":
        page = await session.execute(query.order_by(*trailing).limit(limit + 1))
        tasks = list(page.scalars().all())
    else:
        ordered = query.add_columns(key).order_by(key.desc().nulls_last(), *trailing)
        rows = (await session.execute(ordered.limit(limit + 1))).all()
        tasks = [row[0] for row in rows]
        if len(tasks) > limit:
            last_key = rows[limit - 1][1]
    if len(tasks) <= limit:
        return tasks, None
    last = tasks[limit - 1]
    return tasks[:limit], encode_cursor(sort, last.created_at, last.id, last_key)
