"""B站监控单次观测。仅判读状态，不交付媒体或签发录制许可。"""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked, SessionLease
from finintel.collection.rooms import Observation, bilibili_room, decimal_id
from finintel.db.models import PlatformAccount

from .candidates import CandidateReview, inspect_candidates
from .session import Session


class BiliAdapter(Protocol):
    async def get_room_play_info(self, room_id: str, state: bytes) -> dict[str, object]:
        """仅接受授权 BrowserContext.request 的 getRoomPlayInfo 2xx JSON。"""
        ...


@dataclass(frozen=True, slots=True)
class BiliBinding:
    account_id: UUID
    creator_id: UUID
    mid: str
    room_id: str
    revision: int
    platform: Platform = "bilibili"
    provider_room_id: str | None = None


@dataclass(frozen=True, slots=True)
class BiliPoll:
    at: datetime
    observation: Observation
    candidates: CandidateReview = field(default_factory=lambda: CandidateReview("UNAVAILABLE"))

    binding: BiliBinding | None = field(default=None, repr=False)
    lease: SessionLease | None = field(default=None, repr=False)

    def apply(self, session: Session, *, matched_session: UUID | None = None) -> Session:
        """调用方按场次身份独立匹配，长期房间号不构成同场证据。"""
        return session.observe(self.observation.status, self.at, matched_session=matched_session)


def _parse(payload: object, mid: str, room_id: str) -> Observation:
    if not isinstance(payload, dict):
        return Observation(error="ROOM_UNKNOWN")
    if type(payload.get("code")) is int and payload["code"] == -101:
        raise SessionBlocked("EXPIRED", platform="bilibili")
    result = bilibili_room(payload, mid)
    if result.error:
        return Observation(error=result.error)
    if result.binding != room_id:
        return Observation(error="TARGET_MISMATCH")
    data = payload["data"]
    if not isinstance(data, dict):
        return Observation(error="ROOM_UNKNOWN")
    if any(data.get(flag) is not False for flag in ("is_hidden", "is_locked", "encrypted")):
        return Observation(error="ACCESS_UNCONFIRMED")
    return result


async def poll_bili(
    sessions: PlatformSessions,
    adapter: BiliAdapter,
    account: PlatformAccount,
    at: datetime,
    *,
    expected_lease: SessionLease | None = None,
) -> BiliPoll:
    """传入已脱离数据库事务的绑定快照，写回前仍需核验绑定版本。"""
    if at.utcoffset() != timedelta(0):
        raise ValueError("观测时间必须带 UTC 时区")
    room = decimal_id(account.room_id)
    mid = decimal_id(account.external_uid)
    if (
        account.platform != "bilibili"
        or account.live_enabled is not True
        or account.room_binding_state != "VERIFIED"
        or not room
        or not mid
    ):
        return BiliPoll(at, Observation(error="BINDING_UNAVAILABLE"))

    async def read(state: bytes) -> BiliPoll:
        async with asyncio.timeout(20):
            payload = await adapter.get_room_play_info(room, state)
        observation = _parse(payload, mid, room)
        if observation.status != "LIVE":
            return BiliPoll(at, observation)
        # 只用同一次响应检查候选，媒体不可用不改变平台开播事实。
        return BiliPoll(at, observation, inspect_candidates(payload, mid, room, at))

    try:
        lease = expected_lease or await sessions.acquire("bilibili")
        result = await sessions.request("bilibili", lease, read)
        record = await sessions.store.active("bilibili")
        if not record or not sessions.current(lease, record):
            return BiliPoll(at, Observation(error="LEASE_STALE"))
        return BiliPoll(
            at, result.observation, result.candidates.at_time(datetime.now(UTC)), lease=lease
        )
    except SessionBlocked:
        return BiliPoll(at, Observation(error="AUTH_BLOCKED"))
    except (OSError, ValueError):
        return BiliPoll(at, Observation(error="PLATFORM_UNAVAILABLE"))
