"""M0-F05 离线候选规则。无生产配置、数据库或文件删除入口。"""

from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Literal

GIB = 1024**3


class Pressure(IntEnum):
    NORMAL = 0
    WARN = 1
    PAUSE_NEW = 2
    STOP_ACTIVE = 3


def pressure(total: int, free: int, previous: Pressure) -> Pressure:
    """按独立卷评估。比例与绝对空间任一触发，只有两项都安全才能解除暂停。"""
    if not 0 <= free <= total or total == 0:
        raise ValueError("无效的卷容量")
    used = (total - free) * 100
    if used >= 95 * total or free <= 2 * GIB:
        return Pressure.STOP_ACTIVE
    if previous >= Pressure.PAUSE_NEW and (used >= 85 * total or free <= 10 * GIB):
        return previous
    if used >= 90 * total or free <= 5 * GIB:
        return Pressure.PAUSE_NEW
    if used >= 80 * total or free <= 10 * GIB:
        return Pressure.WARN
    return Pressure.NORMAL


@dataclass(frozen=True)
class Reference:
    """一个尚未释放的逻辑引用，期限由整场封存时间或原作品采集完成时间确定。"""

    kind: Literal["audio", "video", "image", "text"]
    expires_at: datetime | None
    holds: frozenset[str] = frozenset()
    pinned: bool = False
    active_io: bool = False


def releasable(refs: tuple[Reference, ...], now: datetime) -> bool:
    """只预览已封存七天类音视频，缺信息时不授权物理释放。"""
    return (
        bool(refs)
        and now.utcoffset() is not None
        and all(
            ref.kind in ("audio", "video")
            and ref.expires_at is not None
            and ref.expires_at.utcoffset() is not None
            and ref.expires_at <= now
            and not (ref.holds or ref.pinned or ref.active_io)
            for ref in refs
        )
    )


def spool_admitted(
    pending: int, incoming: int, oldest_s: int, *, capacity: int, max_age_s: int
) -> bool:
    if min(pending, oldest_s) < 0 or min(incoming, capacity, max_age_s) <= 0:
        raise ValueError("无效的暂存容量或时间")
    return pending + incoming <= capacity and oldest_s < max_age_s
