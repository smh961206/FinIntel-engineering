"""账号预算、授权启用时间和身份核验，无数据库或平台调用。"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, PlatformAccount, Setting
from finintel.live_policy import AccountLiveAI, Policy, check_account_budget, permitted


def policy_fixture() -> tuple[LiveSession, PlatformAccount, Setting]:
    account = PlatformAccount(
        id=uuid4(),
        creator_id=uuid4(),
        platform="douyin",
        external_uid="fixture",
        platform_user_id="456",
        web_rid="123",
        live_enabled=True,
        room_binding_state="VERIFIED",
    )
    now = datetime.now(UTC)
    live = LiveSession(
        id=uuid4(),
        account_id=account.id,
        creator_id=account.creator_id,
        content_id=uuid4(),
        room_id="123",
        created_at=now,
    )
    policy = Policy(
        settings=AccountLiveAI(
            revision=3,
            asr=True,
            correction=True,
            reading=True,
            session_cny="1.25",
            day_cny="3",
            month_cny="20",
        ),
        creator_id=account.creator_id,
        platform=account.platform,
        external_uid=account.external_uid,
        platform_user_id=account.platform_user_id,
        room=account.web_rid,
        since={"asr": now, "reading": now, "correction": now + timedelta(seconds=1)},
    )
    return live, account, Setting(value=policy.model_dump(mode="json"))


def test_independent_start_and_rebinding() -> None:
    live, account, row = policy_fixture()
    assert permitted(live, account, row, "asr")
    assert permitted(live, account, row, "reading")
    assert not permitted(live, account, row, "correction")
    live.created_at += timedelta(seconds=2)
    assert permitted(live, account, row, "correction")
    account.platform_user_id = "999"
    assert not permitted(live, account, row, "correction")
    account.platform_user_id = "456"
    account.web_rid = "999"
    assert not permitted(live, account, row, "asr")


@pytest.mark.parametrize(
    "changes",
    [
        {"asr": False},
        {"day_cny": "0"},
        {"month_cny": "1e3"},
        {"session_cny": "0.000000001"},
        {"revision": -1},
    ],
)
def test_invalid_settings(changes: dict[str, object]) -> None:
    _, _, setting = policy_fixture()
    with pytest.raises(ValidationError):
        AccountLiveAI.model_validate(
            {**Policy.model_validate(setting.value).settings.model_dump(), **changes}
        )


@pytest.mark.parametrize(
    ("spent", "expected"),
    [
        (("1.24", "2.99", "19.99"), None),
        (("1.24000001", "0", "0"), "account_session_limit"),
        (("0", "3", "0"), "account_day_limit"),
        (("0", "0", "20"), "account_month_limit"),
    ],
)
def test_exact_budget_and_authorized_snapshot(
    spent: tuple[str, str, str], expected: str | None
) -> None:
    live, account, setting = policy_fixture()
    db = Mock(spec=AsyncSession)
    selection, usage = Mock(), Mock()
    selection.one_or_none.return_value = (live, account, setting)
    usage.one.return_value = tuple(map(Decimal, spent))
    db.execute.side_effect = [selection, usage]
    decision = asyncio.run(
        check_account_budget(
            db, live.content_id, "transcript.reading_layout", Decimal("0.01"), uuid4(), uuid4()
        )
    )
    if expected:
        assert decision == expected
    else:
        assert isinstance(decision, AccountLiveAI)
        assert decision.revision == 3
        assert decision.session_cny == "1.25"
