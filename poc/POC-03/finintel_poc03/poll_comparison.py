"""轮询对比的离线排程与核对。输入均为相对秒数及脱敏观测，不访问网络。"""

from dataclasses import dataclass, field
from enum import StrEnum
from math import ceil
from statistics import mean
from typing import Literal


class Probe(StrEnum):
    BILI = "bilibili.live"
    LIVE = "douyin.live"
    POSTS = "douyin.posts"

    @property
    def interval(self) -> int:
        return 300 if self == Probe.POSTS else 30

    @property
    def platform(self) -> str:
        return self.value.split(".")[0]


@dataclass(frozen=True)
class Slot:
    probe: Probe
    account: str
    second: int
    group: str

    def reflow(self, status: Literal["LIVE", "OFFLINE", "UNKNOWN"], *, needed: bool) -> bool:
        return self.probe == Probe.LIVE and status == "LIVE" and needed


@dataclass
class Schedule:
    """模拟单个 Collector。每平台串行，调用方按时间顺序提交已到期的检查。"""

    rounds_per_group: int
    cooldown: dict[str, int] = field(default_factory=dict)
    paused: set[str] = field(default_factory=set)
    active: dict[str, Slot] = field(default_factory=dict)
    next_due: dict[tuple[Probe, str], int] = field(default_factory=dict)
    counts: dict[tuple[Probe, str], int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.rounds_per_group < 1:
            raise ValueError("每组至少一轮")

    def start(self, probe: Probe, account: str, second: int) -> Slot | None:
        platform = probe.platform
        key = (probe, account)
        if (
            platform in self.active
            or platform in self.paused
            or second < self.cooldown.get(platform, 0)
            or second < self.next_due.get(key, 0)
        ):
            return None
        groups = "ABC" if probe == Probe.POSTS else "AB"
        count = self.counts.get(key, 0)
        slot = Slot(probe, account, second, groups[count // self.rounds_per_group % len(groups)])
        self.active[platform] = slot
        self.counts[key] = count + 1
        self.next_due[key] = second + probe.interval
        return slot

    def finish(
        self, slot: Slot, second: int, *, retry_after: int = 0, verification: bool = False
    ) -> None:
        platform = slot.probe.platform
        if self.active.get(platform) != slot or second < slot.second or retry_after < 0:
            raise ValueError("无效或过期的观测")
        del self.active[platform]
        self.cooldown[platform] = second + retry_after
        if verification:
            self.paused.add(platform)

    def verified(self, probe: Probe) -> None:
        self.paused.discard(probe.platform)


@dataclass(frozen=True)
class Page:
    """仅使用合成或脱敏的作者、作品和游标代号。"""

    author: str
    ids: tuple[str, ...]
    cursor: str | None
    valid: bool = True


def new_posts(
    author: str, known: frozenset[str], pages: list[Page], *, covered: bool
) -> frozenset[str] | None:
    """None 表示不可提交。由采集端确认回看范围完整或已到列表末尾。"""
    if not pages or not covered:
        return None
    seen: set[str] = set()
    found: set[str] = set()
    for index, page in enumerate(pages):
        if not page.valid or page.author != author or not all(page.ids):
            return None
        if page.cursor is None:
            if index != len(pages) - 1:
                return None
        elif not page.cursor or not page.ids or page.cursor in seen:
            return None
        else:
            seen.add(page.cursor)
        found.update(page.ids)
    return frozenset(found - known)


@dataclass(frozen=True)
class Measurement:
    requests: int
    response_bytes: int
    duration_ms: int
    discovery_ms: int | None = None

    def __post_init__(self) -> None:
        if min(self.requests, self.response_bytes, self.duration_ms, self.discovery_ms or 0) < 0:
            raise ValueError("指标不得为负")


def summarize(samples: list[Measurement]) -> dict[str, float | None]:
    """单平台、单组、单阶段的描述统计，不据此自动判定验收通过。"""
    if not samples:
        raise ValueError("没有观测")
    elapsed = sorted(s.duration_ms for s in samples)
    delays = sorted(s.discovery_ms for s in samples if s.discovery_ms is not None)
    return {
        "samples": len(samples),
        "mean_requests": mean(s.requests for s in samples),
        "mean_bytes": mean(s.response_bytes for s in samples),
        "mean_ms": mean(elapsed),
        "p95_ms": elapsed[ceil(len(elapsed) * 0.95) - 1],
        "discoveries": len(delays),
        "discovery_p95_ms": delays[ceil(len(delays) * 0.95) - 1] if delays else None,
    }
