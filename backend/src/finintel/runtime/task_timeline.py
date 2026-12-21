"""从保留的状态事件和独立保存的尝试还原时间线。"""

from collections import deque
from datetime import datetime, timedelta
from itertools import pairwise
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import DomainEvent, TaskAttempt
from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.models import EventTopic
from finintel.runtime.states import TASK_TERMINAL_STATES, TaskState
from finintel.runtime.trace_models import TaskTimelinePoint, TaskTracePage


def elapsed(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None or end < start:
        return None
    return (end - start) // timedelta(milliseconds=1)


async def timeline(
    db: AsyncSession, task_id: UUID, state: TaskState, limit: int, cursor: str | None
) -> TaskTracePage:
    # 事件表按全局游标存储。限制单次读取开销，不持有任务锁或事件游标锁。
    await db.execute(text("SET LOCAL statement_timeout = '1500ms'"))
    events = await db.execute(
        select(
            DomainEvent.event_id,
            DomainEvent.created_at,
            DomainEvent.payload["state"].astext,
            DomainEvent.payload["attempt_no"].astext,
        )
        .where(
            DomainEvent.object_id == task_id,
            DomainEvent.topic.in_(
                (
                    EventTopic.TASK_UPDATED,
                    EventTopic.TASK_STARTED,
                    EventTopic.TASK_FAILED,
                    EventTopic.TASK_COMPLETED,
                )
            ),
        )
        .order_by(DomainEvent.event_id)
    )
    attempts = await db.execute(
        select(TaskAttempt.attempt_no, TaskAttempt.started_at, TaskAttempt.ended_at)
        .where(TaskAttempt.task_id == task_id)
        .order_by(TaskAttempt.attempt_no)
    )
    runs = {
        number: TaskTimelinePoint(
            point_id=f"attempt-{number}",
            state=TaskState.RUNNING,
            recorded_at=start,
            attempt_no=number,
            duration_ms=elapsed(start, end),
        )
        for number, start, end in attempts
    }
    pending = deque(runs)
    points: list[TaskTimelinePoint] = []
    for event_id, at, value, raw_number in events:
        if value not in TaskState:
            continue
        phase = TaskState(value)
        number = int(raw_number) if raw_number and raw_number.isdecimal() else 0
        # 事件可能已按全局游标清理。先补齐较早的尝试，不把其结束当作任务完成。
        while pending and pending[0] <= number:
            points.append(runs[pending.popleft()])
        if (
            points
            and points[-1].state == phase
            and (phase != TaskState.RUNNING or points[-1].attempt_no == number)
        ):
            continue
        points.append(
            TaskTimelinePoint(
                point_id=f"event-{event_id}",
                state=phase,
                recorded_at=at,
                attempt_no=number or None,
                duration_ms=None,
            )
        )
    points.extend(runs[n] for n in pending)
    if not points or points[-1].state != state:
        points.append(
            TaskTimelinePoint(
                point_id="current", state=state, recorded_at=None, attempt_no=None, duration_ms=None
            )
        )
    for point, following in pairwise(points):
        if point.state != TaskState.RUNNING and point.state not in TASK_TERMINAL_STATES:
            point.duration_ms = elapsed(point.recorded_at, following.recorded_at)

    start = 0
    if cursor is not None:
        for index, point in enumerate(points):
            if point.point_id == cursor:
                start = index + 1
                break
        else:
            raise InvalidTaskInput("执行时间线游标无效")
    page = points[start : start + limit]
    return TaskTracePage(
        items=[*page],
        total_count=len(points),
        next_cursor=page[-1].point_id if start + limit < len(points) else None,
    )
