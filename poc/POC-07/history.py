"""仅验证合成的单一报表指标，输入版本号须来自明确的修订序列。"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from itertools import pairwise

from offline import Result


@dataclass(frozen=True)
class Series:
    provider: str
    symbol: str
    period: str
    metric: str
    currency: str


@dataclass(frozen=True)
class Revision:
    series: Series
    published: datetime | None
    version: int | None
    amount: Result
    scale: str | None


@dataclass(frozen=True)
class Decision:
    status: str
    selected: Revision | None = None
    base_amount: Decimal | None = None


def as_of(series: Series, cutoff: datetime, rows: tuple[Revision, ...]) -> Decision:
    """只接收精确发布时间。仅有日期或疑似零点占位时由样本端传 None。"""
    if cutoff.utcoffset() is None:
        raise ValueError("截止时间缺少时区")
    if any(r.series != series for r in rows):
        return Decision("来源或口径不符")
    if any(r.amount.status == "denied" for r in rows):
        return Decision("无权限，数据不可用")
    eligible: dict[int, Revision] = {}
    for row in rows:
        if row.published is None or row.published.utcoffset() is None:
            return Decision("披露时间不明")
        if row.published > cutoff:
            continue
        if row.version is None or row.version < 1:
            return Decision("版本不明")
        if eligible.setdefault(row.version, row) != row:
            return Decision("版本冲突")
    if not eligible:
        return Decision("截止时无可用证据")
    ordered = [eligible[v] for v in sorted(eligible)]
    for left, right in pairwise(ordered):
        assert left.published is not None and right.published is not None
        if left.published > right.published:
            return Decision("版本冲突")
    latest = ordered[-1]
    amount = latest.amount
    value = amount.value
    if amount.status != "ok" or value is None or not value.is_finite():
        return Decision("数值不可用")
    factor = {"元": 1, "千元": 1000, "万元": 10000}.get(latest.scale or "")
    if factor is None or series.currency != "CNY" or amount.unit != series.currency:
        return Decision("币种或单位不明")
    with localcontext() as context:
        context.prec = len(value.as_tuple().digits) + 5
        return Decision("可用", latest, value * factor)
