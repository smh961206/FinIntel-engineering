"""标准直播阶段和无额度账本的离线回归。"""

import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.invariants import reserve_budget
from finintel.db.models import BudgetPeriod
from finintel.live_policy import STAGES, Admission, check_creator_access


@pytest.mark.parametrize("kind", list(STAGES))
def test_standard_stage(kind: str) -> None:
    db = MagicMock(spec=AsyncSession)
    creator = uuid4()
    db.scalar = AsyncMock(side_effect=[creator, None])
    content = uuid4()
    assert asyncio.run(check_creator_access(db, content, kind)) == Admission(
        creator_id=creator, stage=STAGES[kind]
    )
    assert asyncio.run(check_creator_access(db, content, kind)) == "creator_ai_disabled"


@pytest.mark.parametrize("enforce", [False, True])
def test_accounting_beyond_zero_limits(enforce: bool) -> None:
    db = MagicMock(spec=AsyncSession)
    periods = [
        BudgetPeriod(
            id=uuid4(),
            kind=kind,
            currency="CNY",
            limit_amount=Decimal(0),
            reserved_amount=Decimal("2"),
            spent_amount=Decimal("5"),
        )
        for kind in ("day", "month")
    ]
    db.scalar = AsyncMock(side_effect=periods)
    result = asyncio.run(
        reserve_budget(
            db,
            request_key="fixture",
            day_budget_id=periods[0].id,
            month_budget_id=periods[1].id,
            amount=Decimal("123.45678901"),
            currency="CNY",
            enforce_limits=enforce,
        )
    )
    if enforce:
        assert result is None
        db.add.assert_not_called()
    else:
        assert result is not None
        db.add.assert_called_once_with(result)
        assert result.state == "reserved"
    for period in periods:
        assert period.spent_amount == 5
        assert period.reserved_amount == (Decimal(2) if enforce else Decimal("125.45678901"))
