"""常驻调度器的到期待办选取。仅改变候选顺序，锁内准入仍由 TaskRuntime 负责。"""

from __future__ import annotations

from datetime import datetime
from itertools import zip_longest
from uuid import UUID

from sqlalchemy import func, or_, select, tuple_

from finintel.db.base import UTCDateTime
from finintel.db.models import Content, Task
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.service import UNKNOWN_SIDE_EFFECT_REASON, TaskRuntime
from finintel.runtime.states import TaskControl, TaskState


class SchedulerRuntime(TaskRuntime):
    # 仅是进程内扫描位置，重启从最早到期项复查，不作为已处理或已扣费的凭据。
    _cursor: tuple[datetime, UUID] | None = None
    _cutoff: datetime | None = None

    async def _waiting_task_ids(self, *, limit: int) -> list[UUID]:
        if limit <= 0:
            return []
        # 与 TaskRuntime._waiting_task_ids 保持相同筛选条件，尤其不能唤醒平台授权等待。
        due = (
            Task.state.in_(
                (
                    TaskState.PENDING,
                    TaskState.WAITING_DEPENDENCY,
                    TaskState.WAITING_BUDGET,
                    TaskState.WAITING_AUTH,
                    TaskState.RETRY_WAITING,
                )
            ),
            Task.control == TaskControl.NONE,
            Task.available_at <= func.clock_timestamp(),
            or_(
                Task.state != TaskState.RETRY_WAITING,
                Task.control_reason.is_(None),
                Task.control_reason != UNKNOWN_SIDE_EFFECT_REASON,
            ),
            or_(
                Task.state != TaskState.WAITING_AUTH,
                Task.result_manifest["wait_reason"].astext == "analysis_model_unavailable",
            ),
        )
        # 固定本轮扫描上界。持续到达的高优任务不能把页尾无限推远。
        now = func.statement_timestamp(type_=UTCDateTime)
        history_limit = max(1, limit // 2)
        page_size = limit if self._cursor is None else history_limit
        sweep = select(Task.id, Task.available_at, Task.priority, now).where(*due)
        if self._cursor is not None and self._cutoff is not None:
            sweep = sweep.where(
                Task.available_at <= self._cutoff,
                tuple_(Task.available_at, Task.id) > self._cursor,
            )
        async with UnitOfWork(self.database.session_factory) as uow:
            rows = (
                await uow.session.execute(
                    sweep.order_by(Task.available_at, Task.id).limit(page_size + 1)
                )
            ).all()
            if self._cursor is None and len(rows) <= limit:
                # 常态只查一次，无需关联博主。稳定排序保留原有优先级及同级 FIFO。
                return [row[0] for row in sorted(rows, key=lambda row: -row[2])]

            # 积压时一半名额顺序复查，其余按同优先级各博主最新到期项轮转。
            # 同博主多场共用一组，无内容的后台任务归到一组。只选 ID，不提升队列优先级。
            history = rows[:history_limit]
            turn = func.row_number().over(
                partition_by=(Task.priority, Content.creator_id),
                order_by=(Task.available_at.desc(), Task.id),
            )
            fresh = (
                select(Task.id)
                .outerjoin(Content, Content.id == Task.content_id)
                .where(*due)
                .order_by(Task.priority.desc(), turn, Task.available_at.desc(), Task.id)
                .limit(limit)
            )
            recent = (await uow.session.execute(fresh)).scalars().all()

        if len(rows) > len(history):
            self._cursor = history[-1][1], history[-1][0]
            self._cutoff = self._cutoff or history[0][3]
        else:
            self._cursor = self._cutoff = None

        # 前后两次读取可能重叠。交替送入锁内复核，避免第一批 Outbox 全是历史任务。
        old = [row[0] for row in history]
        seen = set(old)
        new = [key for key in recent if key not in seen][: limit - len(old)]
        return [key for pair in zip_longest(old, new) for key in pair if key is not None]
