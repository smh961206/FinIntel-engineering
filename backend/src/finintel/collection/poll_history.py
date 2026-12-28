"""只记录归属于场次的已提交观测，不保留来源响应、取流地址或认证信息。"""

from datetime import datetime, timedelta
from typing import Literal, get_args
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.rooms import Live
from finintel.db.models import AuditLog, LiveSession
from finintel.db.pagination import page_snapshot
from finintel.history import visible

_REASON = Literal["AUTH", "BINDING", "ERROR", "LIMITED", "PAUSED", "VERIFY"]
_OPERATION = "live.poll_observed"
_PAGE = 30


class LivePollEntry(BaseModel):
    id: UUID
    checked_at: AwareDatetime
    duration_ms: int | None = Field(ge=0)
    status: Live
    reason: _REASON | None
    next_at: AwareDatetime | None


class LivePollPage(BaseModel):
    session_id: UUID
    items: list[LivePollEntry]
    next_cursor: UUID | None


def poll_entry(
    session_id: UUID,
    account_id: UUID,
    status: Live,
    reason: str | None,
    started: datetime | None,
    checked: datetime,
    deadline: datetime | None,
) -> AuditLog:
    duration = (
        (checked - started) // timedelta(milliseconds=1) if started and started <= checked else None
    )
    return AuditLog(
        actor="collector",
        operation=_OPERATION,
        object_id=session_id,
        created_at=checked,
        changes={
            "account": str(account_id),
            "status": status,
            "duration_ms": duration,
            "reason": reason if reason in get_args(_REASON) else None,
            "next_at": deadline.isoformat() if deadline else None,
        },
    )


async def poll_page(db: AsyncSession, session_id: UUID, before: UUID | None) -> LivePollPage:
    await page_snapshot(db)
    account = await db.scalar(
        select(LiveSession.account_id).where(
            LiveSession.id == session_id, visible("live", LiveSession.id)
        )
    )
    if not account:
        raise HTTPException(404, "未找到直播会话")
    query = select(AuditLog).where(
        AuditLog.operation == _OPERATION,
        AuditLog.actor == "collector",
        AuditLog.object_id == session_id,
        AuditLog.changes["account"].astext == str(account),
    )
    if before:
        anchor = await db.scalar(query.where(AuditLog.id == before))
        if not anchor:
            raise HTTPException(400, "轮询记录位置失效，请返回最新记录")
        query = query.where(
            tuple_(AuditLog.created_at, AuditLog.id) < tuple_(anchor.created_at, anchor.id)
        )
    rows = list(
        await db.scalars(
            query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(_PAGE + 1)
        )
    )
    return LivePollPage(
        session_id=session_id,
        items=[
            LivePollEntry(
                id=r.id,
                checked_at=r.created_at,
                duration_ms=r.changes["duration_ms"],
                status=r.changes["status"],
                reason=r.changes["reason"],
                next_at=r.changes["next_at"],
            )
            for r in rows[:_PAGE]
        ],
        next_cursor=rows[_PAGE - 1].id if len(rows) > _PAGE else None,
    )
