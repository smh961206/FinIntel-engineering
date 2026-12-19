"""仅合成的授权状态和直播间响应，实际复用平台租约管理器。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.auth.platform_credentials import ActiveCredential, PlatformCredentialStore
from finintel.auth.platform_sessions import PlatformSessions, Verdict
from finintel.db.models import PlatformAccount
from finintel.recording.bili import BiliPoll, poll_bili
from finintel.recording.session import Session

NOW = datetime(2026, 12, 17, tzinfo=UTC)


class Sample:
    def __init__(self) -> None:
        self.account = PlatformAccount(
            platform="bilibili",
            live_enabled=True,
            room_binding_state="VERIFIED",
            room_id="456",
            external_uid="123",
        )
        self.record = ActiveCredential("bilibili", uuid4(), "fixture", b"fixture", "VALID", NOW)
        self.store = Mock(spec=PlatformCredentialStore)
        self.store.active = AsyncMock(return_value=self.record)
        self.store.decrypt.return_value = b"synthetic"
        self.store.record_check = AsyncMock(return_value=True)
        self.identity = Mock()
        self.identity.verify = AsyncMock(return_value=Verdict.VALID)
        self.sessions = PlatformSessions(self.store, self.identity)
        self.data: dict[str, object] = {
            "uid": 123,
            "room_id": 456,
            "live_status": 1,
            "is_hidden": False,
            "is_locked": False,
            "encrypted": False,
        }
        self.adapter = Mock()
        self.adapter.get_room_play_info = AsyncMock(return_value={"code": 0, "data": self.data})

    def poll(self, seconds: int = 0) -> BiliPoll:
        return asyncio.run(
            poll_bili(self.sessions, self.adapter, self.account, NOW + timedelta(seconds=seconds))
        )


def test_session_identity_and_offline_window() -> None:
    sample = Sample()
    session = Session(uuid4(), NOW - timedelta(seconds=1))
    live = sample.poll()
    sample.adapter.get_room_play_info.assert_awaited_once_with("456", b"synthetic")
    with pytest.raises(ValueError, match="核验场次"):
        live.apply(session)
    current = live.apply(session, matched_session=session.session_id)
    assert current.status == "LIVE"
    assert live.apply(session, matched_session=uuid4()).state == "FINALIZING"
    sample.data["live_status"] = 0
    suspect = sample.poll(1).apply(current)
    assert suspect.state == "SUSPECT_END"
    sample.data["live_status"] = True
    uncertain = sample.poll(121).apply(suspect)
    assert uncertain.status == "UNKNOWN"
    assert uncertain.offline_since is None
    sample.data["live_status"] = 2
    again = sample.poll(122).apply(uncertain)
    assert again.state == "SUSPECT_END"
    assert sample.poll(242).apply(again).state == "FINALIZING"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("room_id", "999"),
        ("uid", "321"),
        ("uid", True),
        ("is_hidden", True),
        ("is_locked", True),
        ("encrypted", True),
        ("encrypted", 0),
        ("live_status", "0"),
    ],
)
def test_untrusted(key: str, value: object) -> None:
    sample = Sample()
    sample.data[key] = value
    result = sample.poll().observation
    assert result.status == "UNKNOWN"
    assert result.binding is None


@pytest.mark.parametrize("case", ["wrong_platform", "unbound", "disabled", "expired", "replaced"])
def test_no_request(case: str) -> None:
    sample = Sample()
    if case == "wrong_platform":
        sample.account.platform = "douyin"
    elif case == "unbound":
        sample.account.room_binding_state = "CONFLICT"
    elif case == "disabled":
        sample.account.live_enabled = False
    elif case == "expired":
        sample.identity.verify.return_value = Verdict.EXPIRED
    else:
        sample.store.active.side_effect = [sample.record, replace(sample.record, id=uuid4())]
    assert sample.poll().observation.status == "UNKNOWN"
    sample.adapter.get_room_play_info.assert_not_awaited()


def test_inflight_revoke() -> None:
    sample = Sample()
    sample.store.active.side_effect = [
        sample.record,
        sample.record,
        replace(sample.record, state="REVOKED"),
    ]
    assert sample.poll().observation.error == "LEASE_STALE"


def test_auth_failure_invalidates_and_timeout_is_unknown() -> None:
    sample = Sample()
    sample.adapter.get_room_play_info.return_value = {"code": -101}
    assert sample.poll().observation.error == "AUTH_BLOCKED"
    sample.adapter.get_room_play_info.side_effect = TimeoutError("合成错误不应泄露")
    result = sample.poll()
    assert result.observation.error == "PLATFORM_UNAVAILABLE"
    assert sample.identity.verify.await_count == 2
    assert "合成错误" not in repr(result)


def test_live_with_expired_media_keeps_observation_only() -> None:
    sample = Sample()
    codec = {
        "codec_name": "avc",
        "drm": False,
        "current_qn": 80,
        "base_url": "/test.flv",
        "url_info": [{"host": "https://cdn.example", "extra": f"?expires={int(NOW.timestamp())}"}],
    }
    fmt = {"format_name": "flv", "codec": [codec]}
    stream = {"protocol_name": "http_stream", "format": [fmt]}
    sample.data["playurl_info"] = {"playurl": {"stream": [stream]}}
    poll = sample.poll()
    assert poll.observation.status == "LIVE"
    assert poll.candidates.status == "EXPIRED"
    assert not poll.candidates.items
    sample.adapter.get_room_play_info.assert_awaited_once()


@pytest.mark.parametrize("category", ["temporary", "limited", "verification"])
def test_expired_lease_identity_failure_preserves_unknown_and_cooldown(category: str) -> None:
    from finintel.auth.platform_sessions import SessionBlocked
    from finintel.auth.poll_errors import Limited, PollTemporary, VerificationStopped

    async def check() -> None:
        sample = Sample()
        sample.store.active.return_value = replace(sample.record, platform="douyin")
        error = {
            "temporary": PollTemporary("NAV_TIMEOUT"),
            "limited": Limited("90"),
            "verification": VerificationStopped("fixture"),
        }[category]
        sample.identity.verify.side_effect = error
        with pytest.raises(SessionBlocked) as caught:
            await sample.sessions.acquire("douyin")
        assert (
            str(caught.value)
            == {"temporary": "UNKNOWN", "limited": "LIMITED", "verification": "VERIFY"}[category]
        )
        assert caught.value.diagnostic == ("NAV_TIMEOUT" if category == "temporary" else None)
        assert caught.value.retry_after == (90.0 if category == "limited" else None)
        assert sample.store.record_check.await_args.args[1] == "UNKNOWN"
        assert sample.sessions._leases.get("douyin") is None
        # 扫码流程原有 verify 接口仍返回 UNKNOWN。
        verdict, _ = await sample.sessions.verify("douyin", b"fixture")
        assert verdict is Verdict.UNKNOWN

    asyncio.run(check())
