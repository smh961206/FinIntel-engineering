"""事务性数据库通知通道。"""

from __future__ import annotations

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


async def notify_summary_transition(session: AsyncSession) -> None:
    """在总结任务进入终态的事务提交后唤醒主 Worker 的总结扫描器。"""
    await session.execute(
        text("SELECT pg_notify(:channel, '')"),
        {"channel": SUMMARY_TRANSITION_CHANNEL},
    )


__all__ = [
    "OUTBOX_READY_CHANNEL",
    "SUMMARY_TRANSITION_CHANNEL",
    "notify_outbox",
    "notify_summary_transition",
]
