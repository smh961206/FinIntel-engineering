"""身份异常复核和恢复使用合成凭证，不访问平台。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.channel import CollectorAuth, Command, command_timeout
from finintel.auth.nickname import VerifiedNickname
from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import (
    BILIBILI_IDENTITY_ATTEMPTS,
    BILIBILI_IDENTITY_TIMEOUT,
    DOUYIN_IDENTITY_TIMEOUT,
    IdentityAdapter,
    PlatformSessions,
    SessionBlocked,
    Verdict,
)
from finintel.auth.poll_errors import Limited, PollTemporary, VerificationStopped
from finintel.auth.scan_sessions import ScanSessions
from finintel.db.session import Database


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_identity_commands_allow_all_check_attempts(platform: Platform) -> None:
    required = (
        DOUYIN_IDENTITY_TIMEOUT
        if platform == "douyin"
        else BILIBILI_IDENTITY_ATTEMPTS * BILIBILI_IDENTITY_TIMEOUT
    )
    assert command_timeout(Command(action="start", platform=platform)) > required
    assert command_timeout(Command(action="recheck", platform=platform)) > required
    assert command_timeout(Command(action="credentials")) == 25


def test_bilibili_transient_probe_retries_without_replaying_limit() -> None:
    async def exercise() -> None:
        adapter = Mock(spec=IdentityAdapter)
        sessions = PlatformSessions(Mock(spec=PlatformCredentialStore), adapter)
        adapter.verify = AsyncMock(side_effect=[PollTemporary("NAV_TIMEOUT"), Limited("30")])
        with pytest.raises(Limited) as caught:
            await sessions.verify("bilibili", b"fixture", preserve_poll_failures=True)
        assert caught.value.delay == 30
        assert adapter.verify.await_count == 2

    asyncio.run(exercise())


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


@pytest.mark.parametrize(
    ("platform", "direct"),
    [("bilibili", False), ("bilibili", True), ("douyin", False), ("douyin", True)],
)
def test_poll_reserves_lease_time_before_request(platform: Platform, direct: bool) -> None:
    async def exercise() -> None:
        clock = Mock(return_value=100.0)
        record = ActiveCredential(platform, uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(return_value=record)
        store.decrypt.return_value = b"fixture"
        store.record_check = AsyncMock(return_value=True)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(return_value=Verdict.VALID)
        sessions = PlatformSessions(
            store, adapter, clock=clock, douyin_direct=direct, bilibili_direct=direct
        )
        acquire = sessions.acquire_direct if direct else sessions.acquire
        original = await acquire(platform, min_remaining=20)
        clock.return_value = 135.0
        assert await acquire(platform, min_remaining=20) is original
        clock.return_value = 145.0
        refreshed = await acquire(platform, min_remaining=20)
        assert refreshed is not original
        assert refreshed.deadline == 205.0
        if direct:
            # 另一轮同凭证提前续签不撤销仍在原有效期内的直连请求。
            assert sessions.current(original, record)
            operation = AsyncMock(return_value="complete")
            assert await sessions.request(platform, original, operation) == "complete"
            sessions.invalidate(original)
            assert not sessions.current(original, record)
            assert sessions.current(refreshed, record)
        else:
            assert not sessions.current(original, record)
        # 一次真实房间查询跨过原租约 160 秒终点，结果仍由新租约核验。
        clock.return_value = 163.0
        assert sessions.current(refreshed, record)
        assert not sessions.current(original, record)
        assert not sessions.current(refreshed, replace(record, state="REVOKED"))
        assert adapter.verify.await_count == (0 if direct else 2)
        if direct:
            third = await acquire(platform, min_remaining=60)
            assert sessions.current(refreshed, record)
            sessions.invalidate(refreshed, credential_invalid=True)
            assert not sessions.current(refreshed, record)
            assert not sessions.current(third, record)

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
        # 多路监控与普通强制刷新共用身份冷却，不能提前重复连接。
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


@pytest.mark.parametrize(
    ("platform", "first_failure"),
    [
        ("douyin", VerificationStopped("本人验证未完成")),
        ("douyin", PollTemporary("NO_RESPONSE")),
        ("bilibili", PollTemporary("NO_RESPONSE")),
    ],
    ids=["douyin-verify", "douyin-unknown", "bilibili-unknown"],
)
def test_manual_recheck_bypasses_retryable_identity_cooldown(
    platform: Platform, first_failure: Exception
) -> None:
    async def exercise() -> None:
        current = 1000.0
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
        attempts = 2 if platform == "bilibili" else 1
        adapter.verify = AsyncMock(
            side_effect=[first_failure] * attempts + [VerifiedNickname("测***试")]
        )
        sessions = PlatformSessions(store, adapter, clock=lambda: current)

        # 自动复核失败后保留原凭证并进入冷却；强制普通 acquire 也不能提前重试。
        await sessions.recheck_due(platform)
        assert adapter.verify.await_count == attempts
        assert record.state == "UNKNOWN"
        info = sessions.retry_info(record)
        assert info
        assert info[0] in {"VERIFY", "NO_RESPONSE"}
        with pytest.raises(SessionBlocked):
            await sessions.acquire(platform, force=True)
        await sessions.recheck_due(platform)
        assert adapter.verify.await_count == attempts

        # 用户点击重新检查时必须立即开始一轮新复核，成功后清除冷却。
        await sessions.manual_recheck(platform)
        assert adapter.verify.await_count == attempts + 1
        assert record.state == "VALID"
        assert sessions.retry_info(record) is None

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("first_failure", "reason"),
    [(Limited("120"), "LIMITED"), (Verdict.PERMISSION_DENIED, "PERMISSION_DENIED")],
)
def test_manual_recheck_respects_platform_cooldown(first_failure: object, reason: str) -> None:
    async def exercise() -> None:
        current = 1000.0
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
        if isinstance(first_failure, Exception):
            adapter.verify = AsyncMock(side_effect=[first_failure, VerifiedNickname("抖***号")])
        else:
            adapter.verify = AsyncMock(side_effect=[first_failure, VerifiedNickname("抖***号")])
        sessions = PlatformSessions(store, adapter, clock=lambda: current)

        await sessions.recheck_due("douyin")
        info = sessions.retry_info(record)
        assert info
        assert info[0] == reason
        await sessions.manual_recheck("douyin")
        assert adapter.verify.await_count == 1

        # 到期后仍可由用户主动重检恢复。
        current += 121
        await sessions.manual_recheck("douyin")
        assert adapter.verify.await_count == 2
        assert record.state == "VALID"

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("stage", ["loading", "checking", "saving"])
def test_manual_recheck_joins_inflight_check_even_after_transient_failure(
    platform: Platform,
    stage: str,
) -> None:
    async def exercise() -> None:
        record = ActiveCredential(platform, uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.decrypt.return_value = b"fixture"
        started, release = asyncio.Event(), asyncio.Event()

        async def pause(at: str) -> None:
            if stage == at:
                started.set()
                await release.wait()

        async def active(_: Platform) -> ActiveCredential:
            await pause("loading")
            return record

        async def save(_: ActiveCredential, state: str, **kwargs: object) -> bool:
            nonlocal record
            await pause("saving")
            record = replace(record, state=state, checked_at=datetime.now(UTC))
            return True

        async def unavailable(*args: object) -> None:
            await pause("checking")
            raise PollTemporary("NAV_TIMEOUT")

        store.active = AsyncMock(side_effect=active)
        store.record_check = AsyncMock(side_effect=save)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=unavailable)
        sessions = PlatformSessions(store, adapter)
        first = asyncio.create_task(
            sessions.manual_recheck(platform)
            if stage == "loading"
            else sessions.recheck_due(platform)
        )
        await started.wait()
        asyncio.get_running_loop().call_soon(release.set)
        await sessions.manual_recheck(platform)
        await first
        assert record.state == "UNKNOWN"
        assert adapter.verify.await_count == (2 if platform == "bilibili" else 1)
        store.record_check.assert_awaited_once()

    asyncio.run(asyncio.wait_for(exercise(), 1))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_concurrent_recovery_respects_backoff_and_does_not_block_other_platform(
    platform: Platform,
) -> None:
    async def exercise() -> None:
        other: Platform = "douyin" if platform == "bilibili" else "bilibili"
        now = 1000.0
        records = {
            p: ActiveCredential(p, uuid4(), "fixture", b"cipher", "VALID", None)
            for p in (platform, other)
        }
        original = records[platform]
        store = Mock(spec=PlatformCredentialStore)
        store.active.side_effect = records.__getitem__
        store.decrypt.return_value = b"fixture"

        async def save(expected: ActiveCredential, state: str, **_: object) -> bool:
            assert expected == records[expected.platform]
            records[expected.platform] = replace(
                expected, state=state, checked_at=datetime.now(UTC)
            )
            return True

        calls: list[Platform] = []
        failure: Exception | None = None

        async def verify(p: Platform, _: bytes) -> Verdict:
            calls.append(p)
            await asyncio.sleep(0)
            if p == platform and failure:
                raise failure
            return Verdict.VALID

        store.record_check.side_effect = save
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify.side_effect = verify
        sessions = PlatformSessions(
            store, adapter, clock=lambda: now, douyin_direct=True, bilibili_direct=True
        )

        async def burst() -> None:
            await asyncio.gather(*(sessions.recheck_due(platform) for _ in range(24)))

        for error, cooldown in (
            (PollTemporary("NO_RESPONSE"), 60),
            (TimeoutError(), 120),
            (Limited("330"), 330),
        ):
            failure = error
            before = calls.count(platform)
            await asyncio.gather(burst(), sessions.recheck_due(other))
            expected = 2 if platform == "bilibili" and not isinstance(error, Limited) else 1
            assert calls.count(platform) == before + expected
            assert records[platform].state == "UNKNOWN"
            assert records[other].state == "VALID"
            assert not sessions.checking(platform)
            now += cooldown - 1
            await burst()
            if isinstance(error, Limited):
                await sessions.manual_recheck(platform)
                with pytest.raises(SessionBlocked, match="LIMITED"):
                    await sessions.acquire_direct(platform)
            else:
                assert (await sessions.acquire_direct(platform)).credential_id == original.id
            assert (await sessions.acquire_direct(other)).credential_id == records[other].id
            assert calls.count(platform) == before + expected
            now += 1

        failure = None
        before = calls.count(platform)
        await burst()
        assert calls.count(platform) == before + 1
        assert calls.count(other) == 1
        assert sessions.retry_info(records[platform]) is None
        assert records[platform].state == "VALID"
        assert records[platform].ciphertext == original.ciphertext
        assert (await sessions.acquire_direct(platform)).credential_id == original.id

    asyncio.run(exercise())


def test_collector_recheck_command_uses_manual_identity_check() -> None:
    async def exercise() -> None:
        collector = object.__new__(CollectorAuth)
        collector.sessions = Mock(spec=PlatformSessions)
        collector.sessions.manual_recheck = AsyncMock()
        with patch.object(collector, "credential", AsyncMock(return_value=None)):
            reply = await collector.dispatch(Command(action="recheck", platform="douyin"))
        assert reply.status == 200
        collector.sessions.manual_recheck.assert_awaited_once_with("douyin")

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


def test_direct_lease_runs_while_identity_is_temporarily_unknown() -> None:
    async def exercise() -> None:
        current = 100.0
        record = ActiveCredential("douyin", uuid4(), "fixture", b"cipher", "UNKNOWN", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(side_effect=lambda _: record)
        store.decrypt.return_value = b"fixture-state"
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=AssertionError("identity endpoint must not run"))
        sessions = PlatformSessions(store, adapter, clock=lambda: current, douyin_direct=True)

        lease = await sessions.acquire_direct()
        assert lease.direct
        assert not lease.grace
        assert lease.deadline == 160.0
        adapter.verify.assert_not_awaited()
        assert sessions.current(lease, record)

        called: list[bytes] = []

        async def operation(state: bytes) -> str:
            called.append(state)
            return "direct-result"

        assert await sessions.request("douyin", lease, operation) == "direct-result"
        assert called == [b"fixture-state"]

        # 到期只续签传输租约，身份端点继续不参与；后台普通 acquire 的失败也不撤销它。
        current = 161.0
        renewed = await sessions.maintain_recording("douyin", lease)
        assert renewed.direct
        assert renewed.deadline == 221.0
        adapter.verify = AsyncMock(side_effect=PollTemporary("NO_RESPONSE"))
        store.record_check = AsyncMock(return_value=True)
        with pytest.raises(SessionBlocked, match="UNKNOWN"):
            await sessions.acquire("douyin")
        assert sessions.current(renewed, record)

    asyncio.run(exercise())


@pytest.mark.parametrize("state", ["EXPIRED", "REVOKED"])
def test_direct_lease_stops_on_definitive_credential_state(state: str) -> None:
    async def exercise() -> None:
        record = ActiveCredential("douyin", uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(side_effect=lambda _: record)
        store.decrypt.return_value = b"fixture-state"
        adapter = Mock(spec=IdentityAdapter)
        sessions = PlatformSessions(store, adapter, douyin_direct=True)
        lease = await sessions.acquire_direct()
        updated = replace(record, state=state)
        store.active = AsyncMock(return_value=updated)
        assert not sessions.current(lease, updated)
        with pytest.raises(SessionBlocked, match=state):
            await sessions.maintain_recording("douyin", lease)
        with pytest.raises(SessionBlocked, match="STALE"):
            await sessions.request("douyin", lease, AsyncMock())

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_direct_mode_rechecks_identity_only_when_due(platform: Platform) -> None:
    async def exercise() -> None:
        record = ActiveCredential(
            platform, uuid4(), "fixture", b"cipher", "VALID", datetime.now(UTC)
        )
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(return_value=record)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(return_value=Verdict.VALID)
        sessions = PlatformSessions(store, adapter, douyin_direct=True, bilibili_direct=True)
        await sessions.recheck_due(platform)
        adapter.verify.assert_not_awaited()

        older = replace(record, checked_at=datetime.now(UTC) - timedelta(minutes=31))
        store.active.return_value = older
        store.record_check = AsyncMock(return_value=True)
        await sessions.recheck_due(platform)
        adapter.verify.assert_awaited_once()

        # 旧版遗留的临时 UNKNOWN 仍允许低频官方身份复核尝试恢复；直连监控不等待它。
        unknown = replace(record, state="UNKNOWN")
        store.active = AsyncMock(return_value=unknown)
        sessions._retries.clear()
        await sessions.recheck_due(platform)
        assert adapter.verify.await_count == 2

    asyncio.run(exercise())


def test_slow_identity_page_never_holds_direct_transport_or_startup() -> None:
    async def exercise() -> None:
        record = ActiveCredential(
            "douyin", uuid4(), "fixture", b"cipher", "VALID", datetime.now(UTC)
        )
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(
            side_effect=lambda platform: record if platform == "douyin" else None
        )
        store.decrypt.return_value = b"fixture-state"
        store.record_check = AsyncMock(return_value=True)
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_verify(*_: object) -> Verdict:
            entered.set()
            await release.wait()
            return Verdict.UNKNOWN

        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=slow_verify)
        sessions = PlatformSessions(store, adapter, douyin_direct=True)

        await sessions.recheck_all()
        adapter.verify.assert_not_awaited()
        identity = asyncio.create_task(sessions.acquire("douyin", force=True))
        await asyncio.wait_for(entered.wait(), timeout=1)
        lease = await asyncio.wait_for(sessions.acquire_direct(), timeout=0.2)
        assert lease.direct
        release.set()
        with pytest.raises(SessionBlocked):
            await asyncio.wait_for(identity, timeout=1)

    asyncio.run(exercise())


def test_collector_monitor_can_start_while_other_platform_checks_identity() -> None:
    async def exercise(socket: Path) -> None:
        records = {
            platform: ActiveCredential(
                platform,
                uuid4(),
                "fixture",
                b"cipher",
                "VALID",
                None if platform == "bilibili" else datetime.now(UTC),
            )
            for platform in ("bilibili", "douyin")
        }
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(side_effect=records.get)
        store.decrypt.return_value = b"fixture-state"
        store.record_check = AsyncMock(return_value=True)
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_verify(platform: Platform, _: bytes) -> Verdict:
            assert platform == "bilibili"
            entered.set()
            await release.wait()
            return Verdict.VALID

        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=slow_verify)
        sessions = PlatformSessions(store, adapter, douyin_direct=True, bilibili_direct=True)
        scans = Mock(spec=ScanSessions)
        scans.expire_orphans = AsyncMock()
        collector = CollectorAuth(Mock(spec=Database), sessions, scans)
        async with collector.serve(socket):
            await asyncio.wait_for(entered.wait(), timeout=1)
            lease = await asyncio.wait_for(sessions.acquire_direct(), timeout=0.2)
            assert lease.direct
            bili_live = await asyncio.wait_for(sessions.acquire_direct("bilibili"), timeout=0.2)
            assert bili_live.direct
            assert sessions.checking("bilibili")
            adapter.verify.assert_awaited_once()
            # 普通业务请求仍须等身份核验成功，并共用同一次核验。
            bili = asyncio.create_task(sessions.acquire("bilibili"))
            await asyncio.sleep(0)
            assert not bili.done()
            release.set()
            assert (await asyncio.wait_for(bili, timeout=1)).platform == "bilibili"
            adapter.verify.assert_awaited_once()

    with TemporaryDirectory(dir="/tmp", prefix="finintel-auth-") as directory:
        asyncio.run(asyncio.wait_for(exercise(Path(directory) / "collector.sock"), timeout=4))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("error", [Limited("120"), VerificationStopped()])
def test_live_transport_cannot_continue_during_explicit_identity_restriction(
    platform: Platform, error: OSError
) -> None:
    async def exercise() -> None:
        record = ActiveCredential(platform, uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(return_value=record)
        store.record_check = AsyncMock(return_value=True)
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=error)
        sessions = PlatformSessions(store, adapter, douyin_direct=True, bilibili_direct=True)
        lease = await sessions.acquire_direct(platform)
        code = "LIMITED" if isinstance(error, Limited) else "VERIFY"
        with pytest.raises(SessionBlocked, match=code):
            await sessions.acquire(platform)
        unknown = replace(record, state="UNKNOWN")
        store.active.return_value = unknown
        assert not sessions.current(lease, unknown)
        with pytest.raises(SessionBlocked, match=code):
            await sessions.acquire_direct(platform)
        operation = AsyncMock()
        with pytest.raises(SessionBlocked, match=code):
            await sessions.request(platform, lease, operation)
        operation.assert_not_awaited()

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("change", ["revoke", "rotate", "expire", "invalidate", "unchanged"])
def test_request_rechecks_credential_after_target_guard(
    platform: Platform, direct: bool, change: str
) -> None:
    """排队后的账号复核期间可以撤权或换号。首次只读调用也必须在外发前重新确认。"""

    async def exercise() -> None:
        clock = Mock(return_value=100.0)
        record = ActiveCredential(platform, uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(return_value=record)
        store.decrypt.return_value = b"fixture"
        store.record_check = AsyncMock(return_value=True)
        identity = Mock(spec=IdentityAdapter)
        identity.verify = AsyncMock(return_value=Verdict.VALID)
        sessions = PlatformSessions(
            store, identity, clock=clock, douyin_direct=direct, bilibili_direct=direct
        )
        lease = await (sessions.acquire_direct if direct else sessions.acquire)(platform)
        operation = AsyncMock(return_value="fresh")

        async def guard() -> None:
            await asyncio.sleep(0)
            if change == "revoke":
                store.active.return_value = None
            elif change == "rotate":
                store.active.return_value = replace(record, id=uuid4(), ciphertext=b"changed")
            elif change == "expire":
                clock.return_value = lease.deadline
            elif change == "invalidate":
                sessions.invalidate(lease)

        if change == "unchanged":
            assert await sessions.request(platform, lease, operation, guard=guard) == "fresh"
            operation.assert_awaited_once_with(b"fixture")
        else:
            with pytest.raises(SessionBlocked, match="STALE"):
                await sessions.request(platform, lease, operation, guard=guard)
            operation.assert_not_awaited()

    asyncio.run(exercise())
