"""同平台直播、作品共用已落库的限频期限（ADR-059）。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, select

from finintel.auth.platform_credentials import Platform
from finintel.db.models import MonitorCursor, PlatformAccount


def platform_cooldown(platform: Platform, now: datetime) -> Select[UUID]:
    # 不按开关或绑定版本过滤，也不与外层当前账号关联。来源停用后同平台仍须等待。
    return (
        select(MonitorCursor.id)
        .join(PlatformAccount)
        .where(
            PlatformAccount.platform == platform,
            MonitorCursor.kind.in_(("live", "publication")),
            MonitorCursor.cursor_data["reason"].astext == "LIMITED",
            MonitorCursor.next_poll_at > now,
        )
        .correlate(None)
        .limit(1)
    )
