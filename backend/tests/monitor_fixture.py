"""仅隔离回归使用的模拟授权。没有网络出口。"""

import time
from collections.abc import Callable
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import IdentityAdapter, PlatformSessions, SessionLease, Verdict
from finintel.collection.monitor_dispatch import MonitorDispatch, MonitorLimits


async def build(
    limits: MonitorLimits,
    *,
    platform: Platform = "bilibili",
    clock: Callable[[], float] = time.monotonic,
    state: bytes = b"fixture",
) -> tuple[MonitorDispatch, SessionLease]:
    store = Mock(spec=PlatformCredentialStore)
    store.active = AsyncMock(
        return_value=ActiveCredential(platform, uuid4(), "fixture", b"fixture", "VALID", None)
    )
    store.record_check = AsyncMock(return_value=True)
    store.decrypt.return_value = state
    identity = Mock(spec=IdentityAdapter)
    identity.verify = AsyncMock(return_value=Verdict.VALID)
    sessions = PlatformSessions(store, identity, clock=clock)
    lease = await sessions.acquire(platform)
    return MonitorDispatch(platform, sessions, limits, clock=clock), lease
