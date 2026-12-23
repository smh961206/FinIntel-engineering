"""事务性数据库通知通道。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

OUTBOX_READY_CHANNEL = "finintel_outbox_ready"


async def notify_outbox(session: AsyncSession) -> None:
    """在当前事务提交后唤醒 Scheduler；回滚时通知自动丢弃。"""
    await session.execute(
        text("SELECT pg_notify(:channel, '')"),
        {"channel": OUTBOX_READY_CHANNEL},
    )


__all__ = ["OUTBOX_READY_CHANNEL", "notify_outbox"]
