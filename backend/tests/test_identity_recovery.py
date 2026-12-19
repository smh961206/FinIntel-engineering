"""身份异常复核和恢复使用合成凭证，不访问平台。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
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
from finintel.auth.poll_errors import Limited, PollTemporary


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


def test_active_recording_keeps_bounded_grace_but_new_requests_are_blocked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        current = 100.0
        original = ActiveCredential("douyin", uuid4(), "fixture", b"cipher", "VALID", None)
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
        adapter.verify = AsyncMock(return_value=VerifiedNickname("小***明"))
        sessions = PlatformSessions(store, adapter, clock=lambda: current)
        lease = await sessions.acquire("douyin")

        current = 161.0
        adapter.verify = AsyncMock(side_effect=PollTemporary("NO_RESPONSE"))
        with pytest.raises(SessionBlocked, match="UNKNOWN"):
            await sessions.acquire("douyin")
        assert record.state == "UNKNOWN"
        # 普通 acquire 失败不会自动放宽；只有已持有租约的在录流主动续录时才授予宽限。
        assert not sessions.current(lease, record)
        grace = await sessions.maintain_recording("douyin", lease)
        assert grace.grace
        assert grace.credential_id == original.id
        assert grace.deadline == 281.0
        assert not sessions.current(lease, record)
        assert sessions.current(grace, record)
        assert "在录授权暂缓 platform=douyin" in caplog.text

        called = False

        async def operation(_: bytes) -> bytes:
            nonlocal called
            called = True
            return b"unexpected"

        with pytest.raises(SessionBlocked, match="STALE"):
            await sessions.request("douyin", grace, operation)
        assert not called

        current = 221.0
        adapter.verify = AsyncMock(return_value=VerifiedNickname("小***明"))
        restored = await sessions.maintain_recording("douyin", grace)
        assert not restored.grace
        assert record.state == "VALID"
        assert sessions.current(restored, record)
        assert not sessions.current(grace, record)

    asyncio.run(exercise())


def test_recording_grace_expires_without_renewal() -> None:
    async def exercise() -> None:
        current = 100.0
        record = ActiveCredential("douyin", uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(side_effect=lambda _: record)
        store.decrypt.return_value = b"fixture"

        async def save(expected: ActiveCredential, state: str, **kwargs: object) -> bool:
            nonlocal record
            record = replace(record, state=state, checked_at=datetime.now(UTC))
            return True

        store.record_check = AsyncMock(side_effect=save)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(return_value=VerifiedNickname("小***明"))
        sessions = PlatformSessions(store, adapter, clock=lambda: current)
        original = await sessions.acquire("douyin")
        current = 161.0
        adapter.verify = AsyncMock(side_effect=PollTemporary("NO_RESPONSE"))
        with pytest.raises(SessionBlocked):
            await sessions.acquire("douyin")
        grace = await sessions.maintain_recording("douyin", original)
        assert grace.deadline == 281.0

        current = 282.0
        adapter.verify = AsyncMock(side_effect=PollTemporary("NO_RESPONSE"))
        with pytest.raises(SessionBlocked, match="UNKNOWN"):
            await sessions.maintain_recording("douyin", grace)
        assert not sessions.current(grace, record)

    asyncio.run(exercise())


@pytest.mark.parametrize("state", ["EXPIRED", "REVOKED"])
def test_definitive_credential_failure_ends_recording_grace(state: str) -> None:
    async def exercise() -> None:
        current = 100.0
        record = ActiveCredential("douyin", uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(side_effect=lambda _: record)
        store.decrypt.return_value = b"fixture"

        async def save(expected: ActiveCredential, value: str, **kwargs: object) -> bool:
            nonlocal record
            record = replace(record, state=value, checked_at=datetime.now(UTC))
            return True

        store.record_check = AsyncMock(side_effect=save)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(return_value=VerifiedNickname("小***明"))
        sessions = PlatformSessions(store, adapter, clock=lambda: current)
        original = await sessions.acquire("douyin")
        current = 161.0
        adapter.verify = AsyncMock(side_effect=PollTemporary("NO_RESPONSE"))
        with pytest.raises(SessionBlocked):
            await sessions.acquire("douyin")
        grace = await sessions.maintain_recording("douyin", original)
        assert not sessions.current(original, record)
        assert sessions.current(grace, record)

        record = replace(record, state=state)
        assert not sessions.current(grace, record)
        with pytest.raises(SessionBlocked, match=state):
            await sessions.maintain_recording("douyin", grace)

    asyncio.run(exercise())


def test_recording_grace_covers_monitor_status_refresh(caplog: pytest.LogCaptureFixture) -> None:
    from finintel.recording.bili_trial import status_fresh

    now = datetime(2026, 12, 19, 7, 50, 4, tzinfo=UTC)
    last_success = now - timedelta(seconds=76, milliseconds=300)
    grace_until = now + timedelta(seconds=40)
    assert not status_fresh(last_success, now, None)
    assert status_fresh(last_success, now, grace_until)
    assert status_fresh(now - timedelta(seconds=75), now, None)
    assert not status_fresh(last_success, grace_until, grace_until)
    assert not status_fresh(now + timedelta(seconds=1), now, None)
    assert "在录授权暂缓" not in caplog.text
