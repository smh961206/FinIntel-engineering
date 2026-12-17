"""POC-07 合成交易窗口内的绝对价格及相对涨跌幅预测。只接收预先冻结的规则。"""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Literal

type Outcome = Literal[
    "fulfilled",
    "partially_fulfilled",
    "not_fulfilled",
    "pending",
    "unverifiable",
    "condition_not_met",
]
type Condition = Literal["无条件", "满足", "未满足", "未知"]


@dataclass(frozen=True)
class Rule:
    ref: str
    version: int
    symbol: str
    published: datetime
    # 合成交易日历按顺序给出完整交易时段。末次收盘即期限。
    sessions: tuple[tuple[datetime, datetime], ...]
    method: Literal["触达", "期末收盘"]
    direction: Literal[">=", "<="]
    target: Decimal | None
    partial: Decimal | None = None
    condition: str | None = None
    # 两种收益率规则的目标均按百分数输入，10 表示上涨 10%。
    basis: Literal["绝对价格", "明确基价", "发表时最后收盘"] = "绝对价格"
    explicit_base: Decimal | None = None


@dataclass(frozen=True)
class Bar:
    symbol: str
    end: datetime
    available: datetime
    low: Decimal
    high: Decimal
    close: Decimal


@dataclass(frozen=True)
class Review:
    outcome: Outcome
    reason: str
    observed: Decimal | None = None
    base: Decimal | None = None
    base_end: datetime | None = None
    base_available: datetime | None = None
    return_pct: Decimal | None = None


def valid_number(value: Decimal) -> bool:
    """与离线样本相同，最多 30 位整数、18 位小数。"""
    exponent = value.as_tuple().exponent
    return isinstance(exponent, int) and value.adjusted() < 30 and exponent >= -18


def valid_bar(bar: Bar) -> bool:
    return (
        bar.available >= bar.end
        and all(valid_number(v) for v in (bar.low, bar.high, bar.close))
        and 0 < bar.low <= bar.close <= bar.high
    )


def last_close(rule: Rule, bars: tuple[Bar, ...]) -> Bar | Review:
    visible = []
    for bar in bars:
        if bar.symbol != rule.symbol:
            continue
        if bar.end.utcoffset() is None or bar.available.utcoffset() is None:
            return Review("unverifiable", "基准时间不明确")
        if bar.end <= rule.published and bar.available <= rule.published:
            visible.append(bar)
    if not visible:
        return Review("unverifiable", "发表时缺少可用收盘价")
    latest = max(b.end for b in visible)
    candidates = [b for b in visible if b.end == latest]
    if not all(valid_bar(b) for b in candidates):
        return Review("unverifiable", "基准行情不合法")
    if len({b.close for b in candidates}) != 1:
        return Review("unverifiable", "基准收盘价冲突")
    return min(candidates, key=lambda b: b.available)


def evaluate(
    rule: Rule,
    now: datetime,
    bars: tuple[Bar, ...],
    *,
    condition: Condition = "无条件",
    condition_at: datetime | None = None,
    permitted: bool = True,
) -> Review:
    """限定同一已选来源、原币、不复权。条件由外部按原文判定。"""
    relative = rule.basis != "绝对价格"
    base = rule.explicit_base
    if rule.basis == "明确基价":
        if base is None or not valid_number(base) or base <= 0:
            return Review("unverifiable", "明确基价缺失或无效")
    elif base is not None or rule.basis not in ("绝对价格", "发表时最后收盘"):
        return Review("unverifiable", "基准规则冲突")
    target = rule.target
    if (
        not rule.ref.strip()
        or rule.version < 1
        or not rule.symbol.strip()
        or not rule.sessions
        or target is None
        or not valid_number(target)
        or (target < -100 if relative else target <= 0)
    ):
        return Review("unverifiable", "目标或期限不明确")
    if now.utcoffset() is None or rule.published.utcoffset() is None:
        return Review("unverifiable", "时区缺失")
    if rule.method not in ("触达", "期末收盘") or rule.direction not in (">=", "<="):
        return Review("unverifiable", "规则不明确")
    up = rule.direction == ">="
    partial = rule.partial
    if partial is not None and (
        not valid_number(partial)
        or (partial < -100 if relative else partial <= 0)
        or (partial >= target if up else partial <= target)
    ):
        return Review("unverifiable", "部分成立阈值不合法")
    previous = rule.published
    for start, end in rule.sessions:
        if (
            start.utcoffset() is None
            or end.utcoffset() is None
            or start < previous
            or end <= start
        ):
            return Review("unverifiable", "窗口交叠或包含发表前时段")
        previous = end
    if now < previous:
        return Review("pending", "等待期限")
    if rule.condition is not None:
        if not rule.condition.strip() or condition not in ("满足", "未满足"):
            return Review("unverifiable", "条件不可判定")
        if (
            condition_at is None
            or condition_at.utcoffset() is None
            or condition_at < rule.published
        ):
            return Review("unverifiable", "条件证据时间不明确")
        if condition_at > now:
            return Review("pending", "等待条件证据")
        if condition == "未满足":
            return Review("condition_not_met", "条件未满足")
    elif condition != "无条件":
        return Review("unverifiable", "条件与原规则不符")

    if not permitted:
        return Review("unverifiable", "无行情权限")
    source = None
    if rule.basis == "发表时最后收盘":
        selected = last_close(rule, bars)
        if isinstance(selected, Review):
            return selected
        source = selected
        base = source.close
    required = (
        {end for _, end in rule.sessions} if rule.method == "触达" else {previous}
    )
    visible: dict[datetime, Bar] = {}
    for bar in bars:
        if bar.symbol != rule.symbol:
            continue
        if bar.end.utcoffset() is None or bar.available.utcoffset() is None:
            return Review("unverifiable", "行情时间不明确")
        if bar.end not in required or bar.available > now:
            continue
        if not valid_bar(bar):
            return Review("unverifiable", "行情不合法")
        if visible.setdefault(bar.end, bar) != bar:
            return Review("unverifiable", "行情版本冲突")
    if visible.keys() != required:
        return Review("pending", "等待数据")
    if rule.method == "期末收盘":
        price = visible[previous].close
    elif up:
        price = max(b.high for b in visible.values())
    else:
        price = min(b.low for b in visible.values())
    # 先交叉相乘精确比较，再单独计算供展示的收益率。两个 48 位数的积最多 96 位。
    pct = None
    actual = price
    if base is not None:
        with localcontext(Context(prec=110, rounding=ROUND_HALF_EVEN)):
            actual = (price - base) * 100
            target *= base
            if partial is not None:
                partial *= base
            pct = (actual / base).quantize(Decimal("0.000000000001"))
    outcome: Outcome
    reached = actual >= target if up else actual <= target
    if reached:
        outcome, reason = "fulfilled", "达到目标"
    elif partial is not None and (actual >= partial if up else actual <= partial):
        outcome, reason = "partially_fulfilled", "达到预设部分目标"
    else:
        outcome, reason = "not_fulfilled", "未达到目标"
    return Review(
        outcome,
        reason,
        price,
        base,
        source.end if source else None,
        source.available if source else None,
        pct,
    )


def tally(items: tuple[tuple[Rule, Review], ...]) -> tuple[int, Counter[str]]:
    """按逻辑预测去重，冲突版本待确认。仅统计分母，不赋予部分成立权重。"""
    unique: dict[str, set[tuple[Rule, Review]]] = {}
    for rule, review in items:
        unique.setdefault(rule.ref, set()).add((rule, review))
    excluded: Counter[str] = Counter()
    denominator = 0
    for versions in unique.values():
        if len(versions) != 1:
            excluded["版本或结果冲突"] += 1
            continue
        ((_, result),) = versions
        if result.outcome in ("fulfilled", "partially_fulfilled", "not_fulfilled"):
            denominator += 1
        else:
            excluded[result.reason] += 1
    return denominator, excluded
