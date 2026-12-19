"""身份异常复核和恢复使用合成凭证，不访问平台。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.auth.nickname import VerifiedNickname
from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import (
    IdentityAdapter,
    PlatformSessions,
    SessionBlocked,
    Verdict,
)
from finintel.auth.poll_errors import Limited


def test_bilibili_unknown_retried_once_in_same_verification(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=[Verdict.UNKNOWN, VerifiedNickname("小***明")])
        sessions = PlatformSessions(Mock(spec=PlatformCredentialStore), adapter)
        verdict, nickname = await sessions.verify(
            "bilibili", b"fixture", preserve_poll_failures=True
        )
        assert verdict is Verdict.VALID
        assert nickname == VerifiedNickname("小***明")
        assert adapter.verify.await_count == 2
        assert "identity_retry platform=bilibili attempt=1 reason=unknown" in caplog.text

    asyncio.run(exercise())


def test_bilibili_unknown_stops_after_bounded_retry() -> None:
    async def exercise() -> None:
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(return_value=Verdict.UNKNOWN)
        sessions = PlatformSessions(Mock(spec=PlatformCredentialStore), adapter)
        verdict, nickname = await sessions.verify(
            "bilibili", b"fixture", preserve_poll_failures=True
        )
        assert verdict is Verdict.UNKNOWN
        assert nickname is None
        assert adapter.verify.await_count == 2

    asyncio.run(exercise())


def test_bilibili_transient_unknown_does_not_write_unknown_state() -> None:
    async def exercise() -> None:
        record = ActiveCredential(
            "bilibili", uuid4(), "fixture", b"cipher", "VALID", datetime.now(UTC)
        )
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(return_value=record)
        store.decrypt.return_value = b"fixture"
        store.record_check = AsyncMock(return_value=True)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=[Verdict.UNKNOWN, Verdict.VALID])
        sessions = PlatformSessions(store, adapter)

        lease = await sessions.acquire("bilibili", force=True)

        assert lease.credential_id == record.id
        assert adapter.verify.await_count == 2
        store.record_check.assert_awaited_once_with(record, "VALID", nickname=None)

    asyncio.run(exercise())


def test_bilibili_expired_and_limited_are_not_retried() -> None:
    async def exercise() -> None:
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(return_value=Verdict.EXPIRED)
        sessions = PlatformSessions(Mock(spec=PlatformCredentialStore), adapter)
        assert await sessions.verify("bilibili", b"fixture") == (Verdict.EXPIRED, None)
        assert adapter.verify.await_count == 1

        adapter.verify = AsyncMock(side_effect=Limited("120"))
        with pytest.raises(Limited):
            await sessions.verify("bilibili", b"fixture", preserve_poll_failures=True)
        assert adapter.verify.await_count == 1

    asyncio.run(exercise())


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
        bilibili_unknown = platform == "bilibili" and not limited
        adapter.verify = AsyncMock(
            side_effect=(
                [Limited("120"), Verdict.VALID]
                if limited
                else [Verdict.UNKNOWN, Verdict.UNKNOWN, Verdict.VALID]
                if bilibili_unknown
                else [Verdict.UNKNOWN, Verdict.VALID]
            )
        )
        sessions = PlatformSessions(store, adapter, clock=clock)
        await sessions.recheck_due(platform)
        assert record.state == "UNKNOWN"
        assert record.ciphertext == original.ciphertext
        first_checks = 2 if bilibili_unknown else 1
        assert adapter.verify.await_count == first_checks
        info = sessions.retry_info(record)
        assert info
        assert info[0] == ("LIMITED" if limited else "UNKNOWN")
        # 多路监控和手动检查共用身份冷却，不能提前重复连接。
        for _ in range(2):
            with pytest.raises(SessionBlocked):
                await sessions.acquire(platform, force=True)
        await sessions.recheck_due(platform)
        assert adapter.verify.await_count == first_checks
        clock.return_value = 1120.0
        await sessions.recheck_due(platform)
        lease = await sessions.acquire(platform)
        assert lease.credential_id == original.id
        assert record.state == "VALID"
        assert record.ciphertext == original.ciphertext
        assert sessions.retry_info(record) is None
        assert adapter.verify.await_count == first_checks + 1

    asyncio.run(exercise())
