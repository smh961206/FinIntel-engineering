from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from prediction import Bar, Condition, Rule, evaluate, tally

START = datetime(2025, 12, 1, 1, 30, tzinfo=UTC)
CLOSE = START + timedelta(hours=5, minutes=30)
DAY = timedelta(days=1)
END = CLOSE + DAY
TICK = timedelta(microseconds=1)
RULE = Rule(
    "p1",
    1,
    "样本",
    START - TICK,
    ((START, CLOSE), (START + DAY, END)),
    "触达",
    ">=",
    Decimal(12),
)
FIRST = Bar("样本", CLOSE, CLOSE, Decimal(8), Decimal(12), Decimal(10))
LAST = Bar("样本", END, END, Decimal(9), Decimal(11), Decimal("10.01"))
BARS = (FIRST, LAST)


@pytest.mark.parametrize(
    ("rule", "expected", "observed"),
    [
        (RULE, "fulfilled", "12"),
        (replace(RULE, target=Decimal("12.000000000000000001")), "not_fulfilled", "12"),
        (replace(RULE, method="期末收盘"), "not_fulfilled", "10.01"),
        (
            replace(RULE, method="期末收盘", partial=Decimal("10.01")),
            "partially_fulfilled",
            "10.01",
        ),
        (replace(RULE, direction="<=", target=Decimal(8)), "fulfilled", "8"),
        (
            replace(RULE, direction="<=", target=Decimal(7), partial=Decimal(8)),
            "partially_fulfilled",
            "8",
        ),
        (replace(RULE, direction="<=", target=Decimal(7)), "not_fulfilled", "8"),
    ],
)
def test_price_rules(rule: Rule, expected: str, observed: str) -> None:
    out = evaluate(rule, END, (LAST, FIRST, FIRST))
    assert out.outcome == expected and out.observed == Decimal(observed)


@pytest.mark.parametrize(
    "rule",
    [
        replace(RULE, sessions=()),
        replace(RULE, target=None),
        replace(RULE, target=Decimal("NaN")),
        replace(RULE, partial=RULE.target),
        replace(RULE, published=START + TICK),
        replace(RULE, published=START.replace(tzinfo=None)),
        replace(RULE, sessions=tuple(reversed(RULE.sessions))),
    ],
)
def test_ambiguous_or_invalid(rule: Rule) -> None:
    out = evaluate(rule, END, BARS)
    assert out.outcome == "unverifiable" and out.observed is None


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("满足", "fulfilled"),
        ("未满足", "condition_not_met"),
        ("未知", "unverifiable"),
        ("无条件", "unverifiable"),
    ],
)
def test_conditions(condition: Condition, expected: str) -> None:
    rule = replace(RULE, condition="合成条件")
    out = evaluate(rule, END, BARS, condition=condition, condition_at=END)
    assert out.outcome == expected
    assert tally(((rule, out),))[0] == int(condition == "满足")


def test_no_lookahead() -> None:
    assert evaluate(RULE, END - TICK, BARS).reason == "等待期限"
    conditional = replace(RULE, condition="合成条件")
    assert (
        evaluate(
            conditional, END, BARS, condition="满足", condition_at=END + TICK
        ).reason
        == "等待条件证据"
    )
    late = (FIRST, replace(LAST, available=END + TICK))
    assert evaluate(RULE, END, late).reason == "等待数据"
    assert evaluate(RULE, END + TICK, late).outcome == "fulfilled"
    assert evaluate(RULE, END, (LAST,)).reason == "等待数据"
    assert (
        evaluate(replace(RULE, method="期末收盘"), END, (LAST,)).outcome
        == "not_fulfilled"
    )
    assert (
        evaluate(RULE, END, (replace(FIRST, symbol="其他"), LAST)).reason == "等待数据"
    )
    future = replace(LAST, end=END + DAY, available=END + DAY, high=Decimal(99))
    assert evaluate(RULE, END + DAY, (*BARS, future)).observed == 12


@pytest.mark.parametrize(
    "bad",
    [
        replace(LAST, low=Decimal(20)),
        replace(LAST, available=END - TICK),
        replace(LAST, high=Decimal("NaN")),
        replace(LAST, close=Decimal(10)),
    ],
)
def test_invalid_or_conflicting_data(bad: Bar) -> None:
    assert evaluate(RULE, END, (*BARS, bad)).outcome == "unverifiable"


def test_unique_denominator() -> None:
    miss = replace(RULE, ref="p2", method="期末收盘")
    partial = replace(miss, ref="p3", partial=Decimal(10))
    denied = replace(RULE, ref="p4")
    waiting = replace(RULE, ref="p5")
    hit = (RULE, evaluate(RULE, END, BARS))
    items = (
        hit,
        hit,
        (miss, evaluate(miss, END, BARS)),
        (partial, evaluate(partial, END, BARS)),
        (denied, evaluate(denied, END, BARS, permitted=False)),
        (waiting, evaluate(waiting, END, ())),
    )
    assert tally(items) == (3, {"无行情权限": 1, "等待数据": 1})
    edited = replace(RULE, version=2, target=Decimal(13))
    assert tally((hit, (edited, evaluate(edited, END, BARS)))) == (
        0,
        {"版本或结果冲突": 1},
    )
    assert tally(()) == (0, {})


RELATIVE = replace(RULE, basis="发表时最后收盘", target=Decimal(20))
PRIOR = replace(FIRST, end=CLOSE - 4 * DAY, available=CLOSE - 4 * DAY)
RECENT = replace(
    FIRST, end=CLOSE - 3 * DAY, available=RULE.published, close=Decimal(12)
)


def test_baseline_visibility_and_order() -> None:
    late = replace(RECENT, available=RULE.published + TICK)
    other = replace(RECENT, symbol="其他")
    rows = (late, PRIOR, other, *BARS)
    result = evaluate(RELATIVE, END, rows)
    assert result == evaluate(RELATIVE, END, tuple(reversed(rows)))
    assert result.outcome == "fulfilled" and result.return_pct == 20
    assert (result.base, result.base_end, result.base_available) == (
        Decimal(10),
        PRIOR.end,
        PRIOR.available,
    )
    exact = evaluate(RELATIVE, END, (RECENT, PRIOR, *BARS))
    assert (
        exact.base == 12 and exact.return_pct == 0 and exact.outcome == "not_fulfilled"
    )
    assert evaluate(RELATIVE, END, (*BARS, late)).outcome == "unverifiable"
    corrected = replace(late, close=Decimal(11))
    assert evaluate(RELATIVE, END, (*BARS, RECENT, corrected)) == exact


@pytest.mark.parametrize(
    "rows",
    [
        (),
        (replace(RECENT, symbol="其他"),),
        (PRIOR, RECENT, replace(RECENT, close=Decimal(11))),
        (PRIOR, replace(RECENT, close=Decimal(0))),
        (PRIOR, replace(RECENT, available=RECENT.end - TICK)),
        (PRIOR, replace(RECENT, end=RECENT.end.replace(tzinfo=None))),
    ],
)
def test_unusable_baseline(rows: tuple[Bar, ...]) -> None:
    result = evaluate(RELATIVE, END, (*rows, *BARS))
    assert result.outcome == "unverifiable" and result.return_pct is None
    assert tally(((RELATIVE, result),))[0] == 0


@pytest.mark.parametrize(
    "base", [None, Decimal(0), Decimal(-1), Decimal("Infinity"), Decimal("NaN")]
)
def test_no_fallback_from_explicit_base(base: Decimal | None) -> None:
    rule = replace(RELATIVE, basis="明确基价", explicit_base=base)
    assert evaluate(rule, END, (PRIOR, *BARS)).outcome == "unverifiable"


def test_explicit_base_and_signed_targets() -> None:
    rule = replace(
        RELATIVE,
        basis="明确基价",
        explicit_base=Decimal(10),
        direction="<=",
        target=Decimal(-20),
    )
    result = evaluate(rule, END, (RECENT, *BARS))
    assert (
        result.outcome == "fulfilled"
        and result.return_pct == -20
        and result.base_end is None
    )
    partial = replace(rule, target=Decimal(-25), partial=Decimal(-20))
    assert evaluate(partial, END, BARS).outcome == "partially_fulfilled"
    assert (
        evaluate(replace(rule, target=Decimal(-101)), END, BARS).outcome
        == "unverifiable"
    )
    assert (
        evaluate(replace(RELATIVE, explicit_base=Decimal(10)), END, BARS).outcome
        == "unverifiable"
    )
    close = replace(rule, method="期末收盘", direction=">=", target=Decimal("0.1"))
    assert evaluate(close, END, BARS).return_pct == Decimal("0.1")
    assert evaluate(close, END, BARS).outcome == "fulfilled"


def test_rounding_cannot_change_outcome() -> None:
    from decimal import localcontext

    rule = replace(
        RELATIVE,
        basis="明确基价",
        explicit_base=Decimal(9),
        target=Decimal("33.333333333333333334"),
    )
    with localcontext() as context:
        context.prec = 4
        above = evaluate(rule, END, BARS)
        below = evaluate(
            replace(rule, target=Decimal("33.333333333333333333")), END, BARS
        )
    assert above.return_pct == below.return_pct == Decimal("33.333333333333")
    assert above.outcome == "not_fulfilled" and below.outcome == "fulfilled"


def test_permission_before_base_selection() -> None:
    assert evaluate(RELATIVE, END, BARS, permitted=False).reason == "无行情权限"
    assert evaluate(RELATIVE, END - TICK, BARS).reason == "等待期限"
