"""身份异常复核和恢复使用合成凭证，不访问平台。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import (
    IdentityAdapter,
    PlatformSessions,
    SessionBlocked,
    Verdict,
)
from finintel.auth.poll_errors import Limited


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("limited", [False, True])
def test_shared_identity_recovery(platform: Platform, limited: bool) -> None:
    async def exercise() -> None:
        clock = Mock(return_value=1000.0)
        original = ActiveCredential(platform, uuid4(), "fixture", b"cipher", "VALID", None)
        record = original
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(side_effect=lambda _: record)
        store.decrypt.return_value = b"fixture"

        async def save(expected: ActiveCredential, state: str, **kwargs: object) -> bool:
            nonlocal record
            assert expected == record
            record = replace(record, state=state, checked_at=datetime.now(UTC))
            return True

        store.record_check = AsyncMock(side_effect=save)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(
            side_effect=[Limited("120") if limited else Verdict.UNKNOWN, Verdict.VALID]
        )
        sessions = PlatformSessions(store, adapter, clock=clock)
        await sessions.recheck_due(platform)
        assert record.state == "UNKNOWN"
        assert record.ciphertext == original.ciphertext
        info = sessions.retry_info(record)
        assert info
        assert info[0] == ("LIMITED" if limited else "UNKNOWN")
        # 多路监控和手动检查共用身份冷却，不能提前重复连接。
        for _ in range(2):
            with pytest.raises(SessionBlocked):
                await sessions.acquire(platform, force=True)
        await sessions.recheck_due(platform)
        assert adapter.verify.await_count == 1
        clock.return_value = 1120.0
        await sessions.recheck_due(platform)
        lease = await sessions.acquire(platform)
        assert lease.credential_id == original.id
        assert record.state == "VALID"
        assert record.ciphertext == original.ciphertext
        assert sessions.retry_info(record) is None
        assert adapter.verify.await_count == 2

    asyncio.run(exercise())
