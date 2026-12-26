"""事务性数据库通知通道。"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

OUTBOX_READY_CHANNEL = "finintel_outbox_ready"
SUMMARY_TRANSITION_CHANNEL = "finintel_summary_transition"


async def notify_outbox(session: AsyncSession) -> None:
    """在当前事务提交后唤醒 Scheduler；回滚时通知自动丢弃。"""
    await session.execute(
        text("SELECT pg_notify(:channel, '')"),
        {"channel": OUTBOX_READY_CHANNEL},
    )


async def notify_summary_transition(
    session: AsyncSession, content: UUID | None = None, kind: str = "live.summary"
) -> None:
    """通知只携带任务类型和内容编号，接收端重新核验授权。"""
    await session.execute(
        text("SELECT pg_notify(:channel, :content)"),
        {"channel": SUMMARY_TRANSITION_CHANNEL, "content": f"{kind}:{content}" if content else ""},
    )


__all__ = [
    "OUTBOX_READY_CHANNEL",
    "SUMMARY_TRANSITION_CHANNEL",
    "notify_outbox",
    "notify_summary_transition",
]
