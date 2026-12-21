"""博主继承、按阶段生效时间与跨平台共享预算，不访问平台。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from finintel.collection.creator_models import AccountPatch
from finintel.live_policy import (
    OFF,
    CreatorLiveAIWrite,
    LiveAISettings,
    Policies,
    Policy,
    budget_limit,
)

START = datetime(2026, 12, 21, tzinfo=UTC)
ON = LiveAISettings(
    asr=True, correction=False, reading=True, session_cny="1.25", day_cny="3", month_cny="20"
)


def test_inheritance_and_continuous_stages() -> None:
    local = Policy(revision=0, settings=None, since={})
    empty = Policies(Policy(revision=0, settings=OFF, since={}), local, None)
    assert empty.creator_view().custom is None
    assert not empty.global_view().settings.asr
    base = empty.next_policy(ON, START, is_global=True)
    switch = START + timedelta(seconds=1)
    independent = Policies(base, local, None).next_policy(
        ON.model_copy(update={"correction": True, "reading": False}), switch, is_global=False
    )
    assert independent.since == {"asr": START, "correction": switch}
    state = Policies(base, independent, switch)
    later = switch + timedelta(seconds=5)
    assert (
        state.next_policy(ON.model_copy(update={"day_cny": "4"}), later, is_global=True).since
        == base.since
    )
    inherited = state.next_policy(None, later, is_global=False)
    assert inherited.settings is None
    assert inherited.since == {"asr": START, "reading": later}
    current = Policies(base, inherited, later)
    assert (
        current.next_policy(ON, later + timedelta(seconds=2), is_global=False).since
        == inherited.since
    )
    disabled = current.next_policy(OFF, later, is_global=True)
    assert not disabled.since
    next_start = later + timedelta(seconds=3)
    enabled = Policies(disabled, inherited, later).next_policy(ON, next_start, is_global=True)
    assert Policies(enabled, inherited, later).next_policy(
        ON, next_start + timedelta(seconds=1), is_global=False
    ).since == {"asr": next_start, "reading": next_start}


@pytest.mark.parametrize(
    "changes",
    [
        {"asr": False},
        {"day_cny": "0"},
        {"month_cny": "1e3"},
        {"session_cny": "0.000000001"},
        {"revision": -1},
        {"asr": 1},
    ],
)
def test_invalid_settings(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        LiveAISettings.model_validate({**ON.model_dump(), **changes})


def test_only_explicit_null_restores_inheritance_and_account_write_is_retired() -> None:
    assert CreatorLiveAIWrite(global_revision=1, custom=None).custom is None
    with pytest.raises(ValidationError):
        CreatorLiveAIWrite.model_validate({"global_revision": 1})
    with pytest.raises(ValidationError):
        AccountPatch.model_validate({"live_ai": {**ON.model_dump(), "revision": 0}})


@pytest.mark.parametrize(
    ("spent", "expected"),
    [
        (("1.24", "2.99", "19.99"), None),
        (("1.24000001", "0", "0"), "creator_session_limit"),
        (("0", "3", "0"), "creator_day_limit"),
        (("0", "0", "20"), "creator_month_limit"),
    ],
)
def test_exact_budget(spent: tuple[str, str, str], expected: str | None) -> None:
    assert budget_limit(ON, tuple(map(Decimal, spent)), Decimal("0.01")) == expected


@pytest.mark.parametrize("flag", ["timeline", "summary"])
def test_analysis_switch_is_independent_and_not_retroactive(flag: str) -> None:
    legacy = ON.model_dump(exclude={"timeline", "summary"})
    settings = LiveAISettings.model_validate(legacy)
    assert not settings.timeline
    assert not settings.summary
    with pytest.raises(ValidationError):
        LiveAISettings.model_validate({**legacy, "asr": False, "reading": False, flag: True})
    local = Policy(revision=0, settings=None, since={})
    enabled = LiveAISettings.model_validate({**legacy, flag: True})
    base = Policy(revision=1, settings=settings, since={"asr": START, "reading": START})
    now = START + timedelta(days=1)
    policy = Policies(base, local, None).next_policy(enabled, now, is_global=False)
    assert dict(policy.since) == {"asr": START, "reading": START, flag: now}


def test_summary_reserve_only_limits_other_stages() -> None:
    fields = {**ON.model_dump(), "summary": True, "summary_reserve_cny": "0.25"}
    policy = LiveAISettings.model_validate(fields)
    used = (Decimal("1"), Decimal("1"), Decimal("1"))
    assert (
        budget_limit(policy, used, Decimal("0.01"), other_stages=Decimal("1"))
        == "creator_summary_reserve"
    )
    assert budget_limit(policy, used, Decimal("0.25")) is None
    assert budget_limit(policy, used, Decimal("0.26")) == "creator_session_limit"
    assert budget_limit(policy, used, Decimal("0.1"), other_stages=Decimal("0.9")) is None
    for patch in (
        {"summary": False},
        {"summary_reserve_cny": "1.25"},
        {"summary_reserve_cny": "-1"},
    ):
        with pytest.raises(ValidationError):
            LiveAISettings.model_validate({**fields, **patch})
