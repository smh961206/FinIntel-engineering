"""Consistent REST snapshot for the global SSE stream."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finintel.collection.creator_models import CreatorView
from finintel.collection.creator_query import creator_query, load_history
from finintel.db.models import (
    BudgetPeriod,
    EventCursor,
    LiveSession,
    Notification,
    Task,
    TaskAttempt,
    UsageLedger,
)
from finintel.db.session import Database
from finintel.live_read import session_query, sessions
from finintel.runtime.ledger_usage import ledger_audio_seconds, ledger_tokens
from finintel.runtime.models import BudgetDTO, SnapshotDTO, StorageDTO
from finintel.runtime.service import ACTIVE_TASK_STATES, TaskView


@dataclass(frozen=True, slots=True)
class StorageSnapshot:
    total_bytes: int = 0
    free_bytes: int = 0
    media_bytes: int = 0
    protected_bytes: int = 0
    state: str = "not_configured"

    def dto(self) -> StorageDTO:
        return StorageDTO(
            total_bytes=self.total_bytes,
            free_bytes=self.free_bytes,
            media_bytes=self.media_bytes,
            protected_bytes=self.protected_bytes,
            state=self.state,
        )


class SnapshotService:
    def __init__(
        self,
        database: Database,
        *,
        storage: StorageSnapshot | None = None,
    ) -> None:
        repeatable_engine = database.engine.execution_options(isolation_level="REPEATABLE READ")
        self._sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(
            repeatable_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        self.storage = storage or StorageSnapshot()

    async def build(self) -> SnapshotDTO:
        async with self._sessions() as session, session.begin():
            cursor = await session.scalar(
                select(EventCursor).where(EventCursor.singleton.is_(True))
            )
            if cursor is None:
                raise RuntimeError("event cursor singleton is missing")
            task_rows = list(
                (
                    await session.execute(
                        select(Task)
                        .where(Task.state.in_(tuple(state.value for state in ACTIVE_TASK_STATES)))
                        .order_by(Task.priority.desc(), Task.created_at, Task.id)
                    )
                )
                .scalars()
                .all()
            )
            attempts = await self._attempt_numbers(session, [task.id for task in task_rows])
            budget = await self._budget(session)
            unread = await session.scalar(
                select(func.count()).select_from(Notification).where(Notification.read_at.is_(None))
            )
            creators = [
                CreatorView.model_validate(row)
                for row in (await session.execute(creator_query().order_by("id"))).mappings()
            ]
            await load_history(session, {creator.id: creator for creator in creators})
            return SnapshotDTO(
                epoch=cursor.epoch,
                cursor=str(cursor.last_id),
                creators=[creator.model_dump(mode="json") for creator in creators],
                live_sessions=[
                    item.model_dump(mode="json")
                    for item in await sessions(
                        session,
                        session_query().where(LiveSession.state.not_in(("CLOSED", "INTERRUPTED"))),
                    )
                ],
                active_tasks=[
                    TaskView(
                        task=task,
                        attempt_no=attempts.get(task.id, 0),
                    ).dto()
                    for task in task_rows
                ],
                budget=budget,
                storage=self.storage.dto(),
                unread_notifications=int(unread or 0),
            )

    @staticmethod
    async def _attempt_numbers(
        session: AsyncSession,
        task_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, int]:
        if not task_ids:
            return {}
        rows = (
            await session.execute(
                select(TaskAttempt.task_id, func.max(TaskAttempt.attempt_no))
                .where(TaskAttempt.task_id.in_(task_ids))
                .group_by(TaskAttempt.task_id)
            )
        ).all()
        return {task_id: int(attempt_no) for task_id, attempt_no in rows}

    @staticmethod
    async def _budget(session: AsyncSession) -> BudgetDTO:
        periods = list(
            (
                await session.execute(
                    select(BudgetPeriod)
                    .where(
                        BudgetPeriod.period_start <= func.clock_timestamp(),
                        BudgetPeriod.period_end > func.clock_timestamp(),
                    )
                    .order_by(BudgetPeriod.period_start.desc())
                )
            )
            .scalars()
            .all()
        )
        by_kind = {period.kind: period for period in periods}
        day = by_kind.get("day")
        month = by_kind.get("month")
        selected = day if day is not None else month
        currency = selected.currency if selected is not None else "CNY"

        def amount(value: Decimal | None) -> str:
            return f"{(value or Decimal('0')):.2f}"

        # 按流水入账时间统计，跨日对账归入确认日。仅汇总真实供应商费用。
        now = func.current_timestamp()
        today = func.date_trunc("day", now, "Asia/Shanghai")
        this_month = func.date_trunc("month", now, "Asia/Shanghai")
        spent = func.sum(UsageLedger.budget_amount)
        tokens = func.sum(ledger_tokens())
        audio = func.sum(ledger_audio_seconds())
        is_today = UsageLedger.created_at >= today
        day_total, month_total, day_tokens, month_tokens, day_audio, month_audio = (
            await session.execute(
                select(
                    spent.filter(is_today),
                    spent,
                    tokens.filter(is_today),
                    tokens,
                    audio.filter(is_today),
                    audio,
                ).where(
                    UsageLedger.created_at >= this_month,
                    UsageLedger.created_at <= now,
                    UsageLedger.budget_currency == currency,
                    UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True),
                )
            )
        ).one()

        return BudgetDTO(
            currency=currency,
            # 旧客户端保留字段，正式任务不使用这些额度。
            daily_limit=amount(day.limit_amount if day else None),
            monthly_limit=amount(month.limit_amount if month else None),
            day_spent=format(day_total or Decimal("0.00"), "f"),
            month_spent=format(month_total or Decimal("0.00"), "f"),
            day_tokens=day_tokens,
            month_tokens=month_tokens,
            day_audio_seconds=day_audio,
            month_audio_seconds=month_audio,
            day_reserved=amount(None if day is None else day.reserved_amount),
            month_reserved=amount(None if month is None else month.reserved_amount),
            revision=1 if selected is not None or month_total else 0,
        )


__all__ = ["SnapshotService", "StorageSnapshot"]
