"""Committed domain events, snapshot cursor reads and SSE framing."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finintel.db.invariants import append_domain_event
from finintel.db.models import DomainEvent, EventCursor
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.errors import UnsupportedEventTopic
from finintel.runtime.models import (
    EventEnvelope,
    EventReadState,
    EventTopic,
    ResetReason,
    StreamResetPayload,
    validate_payload,
)


@dataclass(frozen=True, slots=True)
class ReplayBatch:
    state: EventReadState
    reset_reason: ResetReason | None = None


class DomainEventWriter:
    """Validate and append an event without owning the caller's transaction."""

    async def append(
        self,
        session: AsyncSession,
        *,
        topic: EventTopic | str,
        object_id: uuid.UUID | None,
        payload: dict[str, object],
    ) -> DomainEvent:
        parsed_topic = EventTopic(topic)
        validated = validate_payload(parsed_topic, payload)
        return await append_domain_event(
            session,
            topic=parsed_topic.value,
            object_id=object_id,
            payload=validated.model_dump(mode="json"),
        )


class EventStreamStore:
    """Read compact, commit-ordered batches from short REPEATABLE READ transactions."""

    def __init__(self, database: Database) -> None:
        repeatable_engine = database.engine.execution_options(isolation_level="REPEATABLE READ")
        self._sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(
            repeatable_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def snapshot_control(self) -> tuple[uuid.UUID, int]:
        async with self._sessions() as session, session.begin():
            cursor = await session.scalar(
                select(EventCursor).where(EventCursor.singleton.is_(True))
            )
            if cursor is None:
                raise RuntimeError("event cursor singleton is missing")
            return cursor.epoch, cursor.last_id

    async def read_batch(
        self,
        *,
        expected_epoch: uuid.UUID,
        after: int,
        limit: int = 200,
    ) -> ReplayBatch:
        if after < 0:
            raise ValueError("after cursor cannot be negative")
        if not 1 <= limit <= 1000:
            raise ValueError("SSE batch limit must be between 1 and 1000")

        async with self._sessions() as session, session.begin():
            control = (
                await session.execute(
                    select(
                        EventCursor.epoch,
                        EventCursor.last_id,
                        select(func.min(DomainEvent.event_id)).scalar_subquery(),
                    ).where(EventCursor.singleton.is_(True))
                )
            ).one_or_none()
            if control is None:
                raise RuntimeError("event cursor singleton is missing")
            epoch, high_watermark, earliest_event_id = control

            reset_reason: ResetReason | None = None
            if epoch != expected_epoch:
                reset_reason = ResetReason.EPOCH_CHANGED
            elif after > high_watermark:
                reset_reason = ResetReason.CURSOR_AHEAD
            elif earliest_event_id is None:
                if after < high_watermark:
                    reset_reason = ResetReason.CURSOR_EXPIRED
            elif after < earliest_event_id - 1:
                reset_reason = ResetReason.CURSOR_EXPIRED

            # 当前快照已追平时，范围 (after, high_watermark] 一定为空。
            # 必须先验证代次及保留边界，不能跨事务复用上次水位。
            if reset_reason is not None or after == high_watermark:
                return ReplayBatch(
                    state=EventReadState(
                        epoch=epoch,
                        high_watermark=high_watermark,
                        earliest_event_id=earliest_event_id,
                        events=[],
                    ),
                    reset_reason=reset_reason,
                )

            rows = (
                (
                    await session.execute(
                        select(DomainEvent)
                        .where(
                            DomainEvent.event_id > after,
                            DomainEvent.event_id <= high_watermark,
                        )
                        .order_by(DomainEvent.event_id)
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )

            try:
                events = [self._envelope(row, epoch, high_watermark) for row in rows]
            except (ValidationError, ValueError, UnsupportedEventTopic):
                return ReplayBatch(
                    state=EventReadState(
                        epoch=epoch,
                        high_watermark=high_watermark,
                        earliest_event_id=earliest_event_id,
                        events=[],
                    ),
                    reset_reason=ResetReason.SCHEMA_UNSUPPORTED,
                )
            return ReplayBatch(
                state=EventReadState(
                    epoch=epoch,
                    high_watermark=high_watermark,
                    earliest_event_id=earliest_event_id,
                    events=events,
                )
            )

    @staticmethod
    def _envelope(row: DomainEvent, epoch: uuid.UUID, high_watermark: int) -> EventEnvelope:
        if row.event_id > high_watermark:
            raise ValueError("event is above the selected snapshot")
        created_at = row.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        return EventEnvelope.model_validate(
            {
                "schema_version": "1",
                "epoch": epoch,
                "event_id": str(row.event_id),
                "occurred_at": created_at,
                "object_id": row.object_id,
                "topic": row.topic,
                "payload": row.payload,
            }
        )


class EventEpochManager:
    """Rotate the database generation after restore or deliberate cutover."""

    def __init__(self, database: Database) -> None:
        self.database = database

    async def rotate(self) -> uuid.UUID:
        async with UnitOfWork(self.database.session_factory) as uow:
            cursor = await uow.session.scalar(
                select(EventCursor).where(EventCursor.singleton.is_(True)).with_for_update()
            )
            if cursor is None:
                raise RuntimeError("event cursor singleton is missing")
            cursor.epoch = uuid.uuid4()
            await uow.flush()
            await uow.commit()
            return cursor.epoch

    async def prune_through(self, event_id: int) -> int:
        """Delete retained events but never decrement the commit-order cursor."""
        if event_id < 0:
            raise ValueError("prune cursor cannot be negative")
        async with UnitOfWork(self.database.session_factory) as uow:
            cursor = await uow.session.scalar(
                select(EventCursor).where(EventCursor.singleton.is_(True)).with_for_update()
            )
            if cursor is None:
                raise RuntimeError("event cursor singleton is missing")
            cutoff = min(event_id, cursor.last_id)
            deleted_ids = (
                (
                    await uow.session.execute(
                        delete(DomainEvent)
                        .where(DomainEvent.event_id <= cutoff)
                        .returning(DomainEvent.event_id)
                    )
                )
                .scalars()
                .all()
            )
            await uow.commit()
            return len(deleted_ids)


def format_sse_event(event: EventEnvelope) -> str:
    data = json.dumps(
        event.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"id: {event.event_id}\nevent: {event.topic.value}\ndata: {data}\n\n"


def format_reset(reason: ResetReason) -> str:
    payload = StreamResetPayload(reason=reason)
    return (
        "event: stream.reset\n"
        f"data: {json.dumps(payload.model_dump(mode='json'), separators=(',', ':'))}\n\n"
    )


def format_heartbeat() -> str:
    return ": ping\n\n"


def event_data(event: EventEnvelope) -> dict[str, Any]:
    """Expose a typed mapping for contract tests without custom JSON encoding."""
    return event.model_dump(mode="json")


__all__ = [
    "DomainEventWriter",
    "EventEpochManager",
    "EventStreamStore",
    "ReplayBatch",
    "event_data",
    "format_heartbeat",
    "format_reset",
    "format_sse_event",
]
