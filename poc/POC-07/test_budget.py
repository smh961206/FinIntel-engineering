from decimal import Decimal

import pytest
from budget import estimate


@pytest.mark.parametrize(("source", "calls"), [("hithink", 26), ("tushare", 28)])
def test_single_source_cap(source: str, calls: int) -> None:
    assert estimate(source) == (calls, Decimal("0.04"))


@pytest.mark.parametrize("source", ["hithink,tushare", "disabled", "auto", ""])
def test_invalid_selection(source: str) -> None:
    with pytest.raises(ValueError, match="单选"):
        estimate(source)
