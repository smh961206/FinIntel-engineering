import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from history import Revision, Series, as_of
from offline import Result

KEY = Series("tushare", "000001.SZ", "2024年合并年报", "经营现金流净额", "CNY")
END = datetime(2025, 12, 31, 16, tzinfo=UTC)
FIRST = Revision(
    KEY, END - timedelta(days=10), 1, Result("ok", Decimal("1.23"), "CNY"), "千元"
)
EDIT = replace(FIRST, version=2, published=END, amount=Result("ok", Decimal(0), "CNY"))


def test_cutoff_and_replay() -> None:
    rows = (EDIT, FIRST, FIRST)
    earlier = as_of(KEY, END - timedelta(microseconds=1), rows)
    assert earlier.selected == FIRST and earlier.base_amount == 1230
    now = as_of(KEY, END.astimezone(ZoneInfo("Asia/Shanghai")), rows)
    assert now.selected == EDIT and now.base_amount == 0
    assert as_of(KEY, END, tuple(reversed(rows))) == now
    assert (
        as_of(
            KEY, END, (replace(EDIT, published=END + timedelta(seconds=1)),)
        ).base_amount
        is None
    )
    with pytest.raises(ValueError, match="时区"):
        as_of(KEY, END.replace(tzinfo=None), rows)


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (replace(EDIT, published=None), "披露时间不明"),
        (replace(EDIT, published=END.replace(tzinfo=None)), "披露时间不明"),
        (replace(EDIT, version=None), "版本不明"),
        (replace(EDIT, version=1), "版本冲突"),
        (replace(EDIT, published=END - timedelta(days=11)), "版本冲突"),
        (replace(EDIT, series=replace(KEY, provider="hithink")), "来源或口径不符"),
        (replace(EDIT, series=replace(KEY, period="2025年中报")), "来源或口径不符"),
        (replace(EDIT, scale=None), "币种或单位不明"),
        (replace(EDIT, scale="万份"), "币种或单位不明"),
        (replace(EDIT, amount=Result("ok", Decimal(1), "USD")), "币种或单位不明"),
        (replace(EDIT, amount=Result("missing")), "数值不可用"),
        (replace(EDIT, amount=Result("ok", Decimal("NaN"), "CNY")), "数值不可用"),
    ],
)
def test_no_silent_fallback(row: Revision, reason: str) -> None:
    for rows in ((row, FIRST), (FIRST, row)):
        decision = as_of(KEY, END, rows)
        assert (
            decision.status == reason
            and decision.base_amount is None
            and decision.selected is None
        )


def test_exact_scale() -> None:
    row = replace(
        FIRST,
        scale="万元",
        amount=Result(
            "ok", Decimal("-123456789012345678901234567890.123456789012345678"), "CNY"
        ),
    )
    assert as_of(KEY, END, (row,)).base_amount == Decimal(
        "-1234567890123456789012345678901234.56789012345678"
    )


def test_recorded_history_gaps() -> None:
    folder = Path(__file__).resolve().parents[2] / "docs/development/poc/POC-07"

    def samples(name: str, op: str) -> list[dict[str, object]]:
        events = (
            json.loads(line)
            for line in (folder / f"{name}-20261217.jsonl").read_text().splitlines()
        )
        return [
            e["checks"] for e in events if e["event"] == "response" and e["op"] == op
        ]

    for op in ("income", "balance", "cashflow"):
        (checks,) = samples("hithink-disclosure", op)
        assert checks["after_cutoff"] and checks["local_midnight"]
    (cash,) = samples("tushare", "cashflow")
    assert cash["rows"] == 2 and "revision" not in cash
