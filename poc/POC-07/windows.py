"""用已核定的逐日交易日历生成预测窗口，不推测未登记日期。"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

type Session = tuple[datetime, datetime]
type Calendar = dict[date, tuple[time, time] | None]


def window(
    published: datetime,
    market: ZoneInfo,
    calendar: Calendar,
    count: int,
    unit: Literal["自然日", "交易日"],
) -> tuple[Session, ...]:
    """仅覆盖明确从发表次日算起、最后一天须有收盘的原始规则。"""
    if published.utcoffset() is None or count < 1 or unit not in ("自然日", "交易日"):
        raise ValueError("预测窗口不明确")
    day = published.astimezone(market).date()
    sessions: list[Session] = []
    remaining = count
    while remaining:
        day += timedelta(days=1)
        if day not in calendar:
            raise ValueError("日历覆盖不足")
        hours = calendar[day]
        if hours is not None:
            start, end = (
                datetime.combine(day, t, market).astimezone(UTC) for t in hours
            )
            if start >= end or start < published:
                raise ValueError("交易时段无效")
            sessions.append((start, end))
        if unit == "自然日" or hours is not None:
            remaining -= 1
        if not remaining and hours is None:
            raise ValueError("自然日到期休市，原规则未指定顺延")
    return tuple(sessions)
