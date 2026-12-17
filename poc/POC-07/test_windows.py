from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from prediction import Bar, Rule, evaluate
from windows import Calendar, window

NY = ZoneInfo("America/New_York")
OPEN = (time(9, 30), time(16))
THANKSGIVING: Calendar = {
    date(2025, 11, 27): None,
    date(2025, 11, 28): (time(9, 30), time(13)),
    date(2025, 11, 29): None,
    date(2025, 11, 30): None,
    date(2025, 12, 1): OPEN,
}
# 上海已是 27 日，纽约仍为 26 日。
PUBLISHED = datetime(2025, 11, 27, 1, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_half_day_and_market_local_date() -> None:
    natural = window(PUBLISHED, NY, THANKSGIVING, 2, "自然日")
    trading = window(PUBLISHED, NY, THANKSGIVING, 2, "交易日")
    early = datetime(2025, 11, 28, 18, tzinfo=UTC)
    assert natural == trading[:1] and natural[0][1] == early
    assert trading[-1][1] == datetime(2025, 12, 1, 21, tzinfo=UTC)
    rule = Rule("窗口", 1, "样本", PUBLISHED, natural, "期末收盘", ">=", Decimal(10))
    bar = Bar(rule.symbol, early, early, Decimal(9), Decimal(11), Decimal(10))
    assert evaluate(rule, early, (bar,)).outcome == "fulfilled"
    assert evaluate(replace(rule, sessions=trading), early, (bar,)).outcome == "pending"


@pytest.mark.parametrize(
    ("month", "friday", "before", "after"), [(3, 7, 21, 20), (10, 31, 20, 21)]
)
def test_us_dst(month: int, friday: int, before: int, after: int) -> None:
    start = date(2025, month, friday)
    calendar: Calendar = {
        start + timedelta(days=i): hours
        for i, hours in enumerate((OPEN, None, None, OPEN))
    }
    sessions = window(
        datetime.combine(start - timedelta(days=1), time(17), NY),
        NY,
        calendar,
        2,
        "交易日",
    )
    assert [end.hour for _, end in sessions] == [before, after]
    assert all(
        end - start_at == timedelta(hours=6, minutes=30) for start_at, end in sessions
    )


def test_market_specific_closures() -> None:
    published = datetime(2025, 9, 30, 9, tzinfo=UTC)
    sh: Calendar = {date(2025, 10, d): None for d in range(1, 9)}
    sh[date(2025, 10, 9)] = (time(9, 30), time(15))
    hk: Calendar = {date(2025, 10, 1): None, date(2025, 10, 2): OPEN}
    assert window(published, ZoneInfo("Asia/Shanghai"), sh, 1, "交易日")[0][1].day == 9
    assert window(published, ZoneInfo("Asia/Hong_Kong"), hk, 1, "交易日")[0][1].day == 2


def test_no_invented_dates() -> None:
    with pytest.raises(ValueError, match="休市"):
        window(PUBLISHED, NY, THANKSGIVING, 1, "自然日")
    with pytest.raises(ValueError, match="覆盖不足"):
        window(PUBLISHED, NY, THANKSGIVING, 3, "交易日")
    with pytest.raises(ValueError, match="覆盖不足"):
        window(PUBLISHED, NY, {date(2025, 11, 28): OPEN}, 1, "交易日")
    with pytest.raises(ValueError, match="不明确"):
        window(PUBLISHED.replace(tzinfo=None), NY, THANKSGIVING, 1, "交易日")
