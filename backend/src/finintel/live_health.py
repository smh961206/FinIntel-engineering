"""按场次和阶段汇总任务，历史失败和当前状态独立展示。"""

import re
from uuid import UUID

from pydantic import AwareDatetime, BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Task, TaskAttempt
from finintel.runtime.states import TASK_TERMINAL_STATES

LABELS = {
    "live_segment.asr": "转写",
    "live_segment.correct": "校对",
    "transcript.reading_layout": "语义分段",
    "live.topics": "时间轴",
    "live.summary": "整场总结",
}


class StageHealth(BaseModel):
    stage: str
    pending: int
    running: int
    failures: int
    retries: int
    last_at: AwareDatetime
    last_error: str | None
    last_task_id: UUID
    state: str


async def stage_health(db: AsyncSession, content: UUID) -> list[StageHealth]:
    attempts = (
        select(TaskAttempt.task_id, func.count().label("n"))
        .join(Task, Task.id == TaskAttempt.task_id)
        .where(Task.content_id == content)
        .group_by(TaskAttempt.task_id)
        .subquery()
    )
    q = (
        select(Task.kind, Task.state, Task.id, Task.updated_at, Task.control_reason, attempts.c.n)
        .outerjoin(attempts, Task.id == attempts.c.task_id)
        .where(Task.content_id == content, Task.kind.in_(LABELS.keys()))
        .order_by(Task.updated_at.desc(), Task.id.desc())
    )
    stats: dict[str, StageHealth] = {}
    for kind, state, key, updated, reason, count in await db.execute(q):
        if kind not in stats:
            stats[kind] = StageHealth(
                stage=LABELS[kind],
                pending=0,
                running=0,
                failures=0,
                retries=0,
                last_at=updated,
                last_error=None,
                last_task_id=key,
                state=state,
            )
        row = stats[kind]
        if state == "RUNNING":
            row.running += 1
        elif state not in TASK_TERMINAL_STATES:
            row.pending += 1
        elif state in ("FAILED", "PARTIAL_SUCCESS"):
            if not row.failures:
                row.last_error = (
                    reason if reason and re.fullmatch("[A-Z][A-Z0-9_]{1,63}", reason) else state
                )
            row.failures += 1
        row.retries += max(0, (count or 0) - 1)
    return [stats[k] for k in LABELS if k in stats]
