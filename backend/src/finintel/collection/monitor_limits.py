"""同平台直播、作品共用已落库的限频期限（ADR-059）。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, select

from finintel.auth.platform_credentials import Platform
from finintel.db.base import UTCDateTime
from finintel.db.models import MonitorCursor, PlatformAccount


def cooldown_until(cursor: MonitorCursor) -> datetime | None:
    """主因是限频时沿用原期限，其他观测与限频重叠时独立保存。"""
    if cursor.cursor_data.get("reason") == "LIMITED":
        return cursor.next_poll_at
    deadline = cursor.cursor_data.get("limited_until")
    return datetime.fromisoformat(deadline) if isinstance(deadline, str) else None


def keep_archived_limit(cursor: MonitorCursor, deadline: datetime) -> None:
    """只保留平台冷却，不保留已解绑账号的监控状态、请求计划或作品检查点。"""
    cursor.state = "ARCHIVED"
    cursor.cursor_data = {"limited_until": deadline.isoformat()}
    cursor.last_success_at = None
    cursor.next_poll_at = None


def platform_cooldown(platform: Platform, now: datetime) -> Select[UUID]:
    # 不按开关或绑定版本过滤，也不与外层当前账号关联。来源停用后同平台仍须等待。
    return (
        select(MonitorCursor.id)
        .join(PlatformAccount)
        .where(
            PlatformAccount.platform == platform,
            MonitorCursor.kind.in_(("live", "publication")),
            (
                (MonitorCursor.cursor_data["reason"].astext == "LIMITED")
                & (MonitorCursor.next_poll_at > now)
            )
            | (MonitorCursor.cursor_data["limited_until"].astext.cast(UTCDateTime) > now),
        )
        .correlate(None)
        .limit(1)
    )
