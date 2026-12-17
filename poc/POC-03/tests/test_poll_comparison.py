"""合成时间和观测，仅验证对比规则。"""

import pytest
from finintel_poc03.poll_comparison import Measurement, Page, Probe, Schedule, new_posts, summarize


@pytest.mark.parametrize(
    ("probe", "period", "groups"),
    [(Probe.BILI, 30, "AABBA"), (Probe.LIVE, 30, "AABBA"), (Probe.POSTS, 300, "AABBCCA")],
)
def test_rotation(probe: Probe, period: int, groups: str) -> None:
    plan = Schedule(2)
    for index, group in enumerate(groups):
        now = index * period
        slot = plan.start(probe, "x", now)
        assert slot and slot.group == group
        plan.finish(slot, now)
        assert plan.start(probe, "x", now + period - 1) is None


@pytest.mark.parametrize(("first", "other"), [(Probe.POSTS, Probe.LIVE), (Probe.LIVE, Probe.POSTS)])
def test_limit(first: Probe, other: Probe) -> None:
    plan = Schedule(2)
    slot = plan.start(first, "x", 0)
    assert slot and not plan.start(other, "y", 1)
    plan.finish(slot, 2, retry_after=90)
    assert plan.start(Probe.BILI, "z", 3)
    assert not plan.start(other, "y", 91)
    resumed = plan.start(other, "y", 92)
    assert resumed
    plan.finish(resumed, 92)
    assert not plan.start(other, "y", 93)


def test_verification_and_slow_request() -> None:
    plan = Schedule(2)
    slot = plan.start(Probe.LIVE, "x", 0)
    assert slot and not plan.start(Probe.LIVE, "x", 65)
    plan.finish(slot, 70, verification=True)
    assert not plan.start(Probe.POSTS, "y", 300)
    plan.verified(Probe.LIVE)
    resumed = plan.start(Probe.LIVE, "x", 301)
    assert resumed and resumed.group == "A"
    with pytest.raises(ValueError):
        plan.finish(slot, 302)
    assert not plan.start(Probe.POSTS, "y", 303)


@pytest.mark.parametrize("probe", list(Probe))
def test_reflow_only_when_needed(probe: Probe) -> None:
    slot = Schedule(1).start(probe, "x", 0)
    assert slot
    assert not slot.reflow("OFFLINE", needed=True)
    assert not slot.reflow("UNKNOWN", needed=True)
    assert not slot.reflow("LIVE", needed=False)
    assert slot.reflow("LIVE", needed=True) == (probe == Probe.LIVE)


def test_checkpoint() -> None:
    known = frozenset({"pinned", "old"})
    head = Page("x", ("pinned", "new"), "next")
    for bad in [head, Page("y", ("a",), None), Page("x", (), None, False), Page("x", (), "next2")]:
        assert new_posts("x", known, [head, bad], covered=True) is None
    assert new_posts("x", known, [head], covered=False) is None
    pages = [head, Page("x", ("new", "other", "old"), None)]
    delta = new_posts("x", known, pages, covered=True)
    assert delta == frozenset({"new", "other"})
    assert new_posts("x", known | delta, pages, covered=True) == frozenset()


def test_latency_is_not_discovery_delay() -> None:
    samples = [Measurement(1, 100, n) for n in range(1, 21)]
    result = summarize(samples)
    assert result["p95_ms"] == 19 and result["discovery_p95_ms"] is None
    samples.append(Measurement(2, 200, 21, 31000))
    assert summarize(samples)["discovery_p95_ms"] == 31000
    with pytest.raises(ValueError):
        summarize([])
