"""合成账号和授权状态，验证重复懒加载不占用平台资料页。"""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.avatars import AVATAR_RETRY_SECONDS, AvatarAdapter, Avatars
from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import (
    IdentityAdapter,
    PlatformSessions,
    SessionBlocked,
    Verdict,
)
from finintel.auth.poll_errors import Limited, VerificationStopped
from finintel.db.session import Database


class AvatarFixture:
    def __init__(self, platform: Platform) -> None:
        self.account = uuid4()
        self.row = Mock(
            platform=platform, external_uid="account", platform_user_id="1", previous={}
        )
        db = MagicMock(spec=Database)
        result = Mock()
        result.one_or_none.return_value = self.row
        db.session.return_value.__aenter__.return_value.execute = AsyncMock(return_value=result)
        self.credential = ActiveCredential(platform, uuid4(), "test", b"cipher", "VALID", None)
        self.store = Mock(spec=PlatformCredentialStore)
        self.store.active.return_value = self.credential
        self.store.decrypt.return_value = b"fixture"
        self.store.record_check.return_value = True
        self.identity = Mock(spec=IdentityAdapter)
        self.identity.verify.return_value = Verdict.VALID
        self.adapter = Mock(spec=AvatarAdapter)
        self.adapter.avatar_source.return_value = ("https://fixture.invalid/image", {})
        self.adapter.avatar_png.return_value = b"image"
        self.avatars = Avatars(db, PlatformSessions(self.store, self.identity), self.adapter)


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("stage", ["avatar_source", "avatar_png"])
def test_queued_avatar_reads_share_failure_until_deadline(platform: Platform, stage: str) -> None:
    async def exercise() -> None:
        f = AvatarFixture(platform)

        async def slow_failure(*args: object) -> None:
            # 让其余懒加载先排到同一账号的锁上，再结束第一次读取。
            await asyncio.sleep(0)
            raise OSError("private fixture")

        failure = getattr(f.adapter, stage)
        failure.side_effect = slow_failure
        with patch("finintel.auth.avatars.time") as clock:
            clock.monotonic.return_value = 10
            outcomes = await asyncio.gather(
                *(f.avatars.get(f.account) for _ in range(8)), return_exceptions=True
            )
            assert all(isinstance(exc, OSError) for exc in outcomes)
            assert "private fixture" not in repr(outcomes[1:])
            assert "private fixture" not in repr(f.avatars.failures)
            failure.side_effect = None
            clock.monotonic.return_value += AVATAR_RETRY_SECONDS - 1
            with pytest.raises(OSError, match="头像暂不可用"):
                await f.avatars.get(f.account)
            f.adapter.avatar_source.assert_awaited_once()
            clock.monotonic.return_value += 1
            assert await f.avatars.get(f.account) == b"image"
            assert not f.avatars.failures
            assert await f.avatars.get(f.account) == b"image"
            assert f.adapter.avatar_source.await_count == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("change", ["credential_id", "ciphertext", "external_uid", "uid", "manual"])
def test_avatar_cooldown_does_not_block_new_identity_or_refresh(change: str) -> None:
    async def exercise() -> None:
        f = AvatarFixture("douyin")
        f.adapter.avatar_source.side_effect = LookupError
        for _ in range(2):
            with pytest.raises(LookupError):
                await f.avatars.get(f.account)
        f.adapter.avatar_source.assert_awaited_once()
        f.adapter.avatar_source.side_effect = None
        if change == "credential_id":
            f.store.active.return_value = replace(f.credential, id=uuid4())
        elif change == "ciphertext":
            f.store.active.return_value = replace(f.credential, ciphertext=b"rotated")
        elif change == "external_uid":
            f.row.external_uid = "another"
        elif change == "uid":
            f.row.platform_user_id = "2"
        assert await f.avatars.get(f.account, refresh=change == "manual") == b"image"
        assert await f.avatars.get(f.account) == b"image"
        assert f.adapter.avatar_source.await_count == 2
        if change == "manual":
            assert not f.avatars.failures

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "error",
    [Limited("120"), VerificationStopped(), PermissionError(), SessionBlocked("PERMISSION_DENIED")],
)
def test_avatar_limits_are_not_recorded_as_network_failures(error: Exception) -> None:
    async def exercise() -> None:
        f = AvatarFixture("bilibili")
        f.adapter.avatar_source.side_effect = error
        with pytest.raises(type(error)) as caught:
            await f.avatars.get(f.account)
        assert caught.value is error
        assert not f.avatars.failures

    asyncio.run(exercise())


def test_manual_failure_and_cancellation_do_not_throttle_automatic_reads() -> None:
    async def exercise() -> None:
        f = AvatarFixture("douyin")
        f.adapter.avatar_source.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            await f.avatars.get(f.account, refresh=True)
        f.adapter.avatar_source.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await f.avatars.get(f.account)
        f.adapter.avatar_source.side_effect = None
        assert await f.avatars.get(f.account) == b"image"
        assert f.adapter.avatar_source.await_count == 3

    asyncio.run(exercise())


def test_avatar_failures_are_bounded_and_authorization_precedes_cooldown() -> None:
    async def exercise() -> None:
        f = AvatarFixture("bilibili")
        f.adapter.avatar_source.side_effect = TimeoutError
        with patch("finintel.auth.avatars.AVATAR_CACHE_LIMIT", 2):
            for account in (f.account, uuid4(), uuid4()):
                with pytest.raises(TimeoutError):
                    await f.avatars.get(account)
            assert len(f.avatars.failures) == 2
            with pytest.raises(TimeoutError):
                await f.avatars.get(f.account)
            assert f.adapter.avatar_source.await_count == 4
            f.store.active.return_value = replace(f.credential, state="UNKNOWN")
            for refresh in (True, False):
                with pytest.raises(SessionBlocked, match="MISSING"):
                    await f.avatars.get(f.account, refresh=refresh)
            assert f.adapter.avatar_source.await_count == 4

    asyncio.run(exercise())
