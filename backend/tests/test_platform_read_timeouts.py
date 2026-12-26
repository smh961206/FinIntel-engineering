"""只检查本地读取时限、平台限制和取消传播，不发出平台请求。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.browser import BrowserAdapter, controlled
from finintel.auth.douyin_session import ENTER, DouyinSession
from finintel.auth.gateway import DIRECT_STATUS_HEADER, Request, fetch
from finintel.auth.live_endpoints import BILI_IDENTITY_ENDPOINT, REFERER, ROOM_ENDPOINT
from finintel.auth.platform_credentials import ActiveCredential, Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked, Unauthorized, Verdict
from finintel.auth.poll_errors import Limited, VerificationStopped
from finintel.auth.read_timeouts import (
    BILIBILI_PLAY_TIMEOUT,
    BILIBILI_READ_TIMEOUT,
    DIRECT_EXCHANGE_TIMEOUT,
    DIRECT_GATEWAY_TIMEOUT,
    DOUYIN_NAVIGATION_TIMEOUT,
    DOUYIN_PAGE_OBSERVE_SECONDS,
    EXCHANGE_TIMEOUT,
    GATEWAY_TIMEOUT,
    SCAN_CONNECT_TIMEOUT,
    SCAN_PROXY_TIMEOUT,
    read_timeout,
)
from finintel.collection.live_poll import (
    BILIBILI_DISCOVERY_HEDGE,
    BILIBILI_PLAY_PROBE_TIMEOUT,
    BILIBILI_PROBE_TIMEOUT,
    DIRECT_POLL_TIMEOUT,
    DOUYIN_BROWSER_POLL_TIMEOUT,
    DOUYIN_DISCOVERY_HEDGE,
    DOUYIN_ENTER_TIMEOUT,
    LIVE_PROBE_TIMEOUT,
    REGULAR_POLL_TIMEOUT,
    LivePoll,
)
from finintel.db.models import MonitorCursor, PlatformAccount


def test_probe_timeouts_cover_transport_and_stay_within_lease() -> None:
    assert GATEWAY_TIMEOUT < EXCHANGE_TIMEOUT < BILIBILI_READ_TIMEOUT < BILIBILI_PROBE_TIMEOUT
    assert SCAN_CONNECT_TIMEOUT < SCAN_PROXY_TIMEOUT < BILIBILI_PLAY_TIMEOUT
    assert BILIBILI_PLAY_TIMEOUT < BILIBILI_PLAY_PROBE_TIMEOUT < REGULAR_POLL_TIMEOUT
    assert BILIBILI_DISCOVERY_HEDGE + BILIBILI_PROBE_TIMEOUT < REGULAR_POLL_TIMEOUT < 20
    assert DIRECT_GATEWAY_TIMEOUT < DIRECT_EXCHANGE_TIMEOUT < LIVE_PROBE_TIMEOUT
    assert DIRECT_EXCHANGE_TIMEOUT < DOUYIN_ENTER_TIMEOUT
    assert DOUYIN_NAVIGATION_TIMEOUT + DOUYIN_PAGE_OBSERVE_SECONDS < DOUYIN_ENTER_TIMEOUT
    assert DOUYIN_ENTER_TIMEOUT < DOUYIN_BROWSER_POLL_TIMEOUT < DIRECT_POLL_TIMEOUT
    assert DOUYIN_DISCOVERY_HEDGE + LIVE_PROBE_TIMEOUT * 2 < DIRECT_POLL_TIMEOUT < 55


def test_bilibili_scan_and_profile_also_wait_for_gateway() -> None:
    async def exercise() -> None:
        ctx = Mock(route=AsyncMock(), route_web_socket=AsyncMock(), close=AsyncMock())
        browser = Mock(new_context=AsyncMock(return_value=ctx))
        adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture"))
        async with adapter.context("bilibili"):
            ctx.set_default_timeout.assert_called_once_with(BILIBILI_READ_TIMEOUT * 1000)
        ctx.close.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("code", [-412, -509])
def test_bilibili_identity_rate_limit_is_not_an_unknown_response(code: int) -> None:
    adapter = object.__new__(BrowserAdapter)
    with (
        patch.object(adapter, "_get", AsyncMock(return_value={"code": code})),
        pytest.raises(Limited),
    ):
        asyncio.run(adapter.verify("bilibili", b"fixture"))


@pytest.mark.parametrize("url", [BILI_IDENTITY_ENDPOINT, ROOM_ENDPOINT + "?room_id=1"])
@pytest.mark.parametrize("status", [401, 403, 412, 429])
def test_bilibili_read_restrictions_survive_gateway_and_stop_retries(url: str, status: int) -> None:
    reader = AsyncMock()
    reader.read.side_effect = [
        f"HTTP/1.1 {status} Refused\r\n".encode()
        + b"Set-Cookie: private=value\r\nRetry-After: 120\r\nX-FinIntel-Status: 200\r\n"
        + b"Content-Length: 7\r\n\r\nprivate",
        b"",
    ]
    writer = Mock(spec=asyncio.StreamWriter)
    writer.get_extra_info.return_value = ("1.1.1.1", 443)
    with patch("asyncio.open_connection", return_value=(reader, writer)):
        headers, body = asyncio.run(
            fetch(Request(platform="bilibili", url=url), AsyncMock(return_value=("1.1.1.1",)))
        )
    delay = {"retry-after": "120"} if status in (412, 429) else {}
    assert headers == {DIRECT_STATUS_HEADER: str(status), **delay}
    assert body == b""

    route = Mock()
    route.request.method = "GET"
    route.request.url = url
    route.request.resource_type = "document"
    route.request.all_headers = AsyncMock(return_value={})
    route.abort = AsyncMock()
    route.fulfill = AsyncMock()
    with patch("finintel.auth.browser.exchange", AsyncMock(return_value=(headers, body))):
        asyncio.run(controlled(route, "bilibili", Path("fixture"), None))
    route.abort.assert_not_awaited()
    route.fulfill.assert_awaited_once_with(status=status, headers=delay, json={})

    adapter = BrowserAdapter(Mock(), resolve=None, intercept=Path("fixture"))
    page = Mock(url=url)
    page.goto = AsyncMock(
        return_value=Mock(status=status, headers=delay, request=Mock(redirected_from=None))
    )
    ctx = MagicMock()
    ctx.__aenter__.return_value.new_page = AsyncMock(return_value=page)
    with patch.object(adapter, "context", return_value=ctx):
        if url == BILI_IDENTITY_ENDPOINT:
            sessions = PlatformSessions(Mock(), adapter)
            verification = sessions.verify("bilibili", b"fixture", preserve_poll_failures=True)
            if delay:
                with pytest.raises(Limited) as limited:
                    asyncio.run(verification)
                assert limited.value.delay == 120
            else:
                expected = Verdict.EXPIRED if status == 401 else Verdict.PERMISSION_DENIED
                assert asyncio.run(verification) == (expected, None)
        elif delay:
            with pytest.raises(Limited) as limited:
                asyncio.run(adapter.bilibili_room("1", b"fixture"))
            assert limited.value.delay == 120
        elif status == 401:
            with pytest.raises(Unauthorized):
                asyncio.run(adapter.bilibili_room("1", b"fixture"))
        else:
            with pytest.raises(SessionBlocked, match="PERMISSION_DENIED"):
                asyncio.run(adapter.bilibili_room("1", b"fixture"))
    page.goto.assert_awaited_once()


@pytest.mark.parametrize("source", ["identity", "identity_after_lease", "room"])
def test_only_identity_denial_resumes_monitor_after_valid_check(source: str) -> None:
    async def exercise() -> None:
        record = ActiveCredential("bilibili", uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock()
        store.active = AsyncMock(side_effect=lambda _: record)
        store.decrypt.return_value = b"fixture"

        async def save_check(_: ActiveCredential, state: str, **kwargs: object) -> bool:
            nonlocal record
            record = replace(record, state=state, checked_at=datetime.now(UTC))
            return True

        store.record_check = AsyncMock(side_effect=save_check)
        clock = Mock(return_value=100.0)
        adapter = Mock(verify=AsyncMock(return_value=Verdict.PERMISSION_DENIED))
        sessions = PlatformSessions(store, adapter, clock=clock, bilibili_direct=True)
        account = PlatformAccount(
            id=uuid4(),
            platform="bilibili",
            room_id="333",
            room_binding_state="VERIFIED",
            room_binding_revision=1,
        )
        reader = Mock(play_status=AsyncMock(side_effect=SessionBlocked("PERMISSION_DENIED")))
        database = MagicMock()
        poll = LivePoll(database, sessions, reader, "bilibili")
        if source == "identity":
            await sessions.recheck_due("bilibili")
        acquire = sessions.acquire_direct

        async def issue(*args: object, **kwargs: object) -> object:
            lease = await acquire("bilibili")
            if source == "identity_after_lease":
                await sessions.recheck_due("bilibili")
            return lease

        with (
            patch.object(sessions, "acquire_direct", side_effect=issue),
            patch.object(poll, "current", AsyncMock()),
            patch.object(poll, "save", return_value=None) as save,
        ):
            await poll.poll(account)
        assert save.await_args is not None
        assert save.await_args.args[2] == "PAUSED"
        diagnostic = save.await_args.kwargs["diagnostic"]
        if source == "room":
            reader.play_status.assert_awaited_once()
            assert diagnostic == "PERMISSION_DENIED"
        else:
            reader.play_status.assert_not_awaited()
            assert diagnostic == "SESSION_PERMISSION_DENIED"
            await sessions.manual_recheck("bilibili")
            adapter.verify.assert_awaited_once()
            assert record.state == "UNKNOWN"

        cursor = MonitorCursor(
            cursor_data={"revision": 1, "reason": "PAUSED", "diagnostic": diagnostic},
            next_poll_at=None,
        )
        db = database.session.return_value.__aenter__.return_value
        rows = Mock()
        rows.all.return_value = [(account, cursor)]
        db.execute = AsyncMock(return_value=rows)
        db.scalar = AsyncMock(side_effect=[None, None, None, datetime.now(UTC)])
        with patch.object(poll, "poll") as request:
            await poll.tick()
            request.assert_not_awaited()
            clock.return_value += 61
            adapter.verify.return_value = Verdict.VALID
            await sessions.recheck_due("bilibili")
            assert record.state == "VALID"
            await poll.tick()
            if source == "room":
                request.assert_not_awaited()
            else:
                request.assert_awaited_once_with(account)

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("direct", [True, False])
def test_poll_deadline_cancels_unfinished_observation_as_unknown(
    platform: Platform,
    direct: bool,
) -> None:
    async def exercise() -> None:
        sessions = Mock()
        sessions.live_transport_enabled.return_value = direct
        sessions.acquire_direct = AsyncMock()
        sessions.acquire = AsyncMock()
        sessions.remaining.return_value = 60
        poll = LivePoll(Mock(), sessions, Mock(), platform)
        cancelled = asyncio.Event()

        async def blocked(*_: object) -> None:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        key = "DIRECT_POLL_TIMEOUT" if direct else "REGULAR_POLL_TIMEOUT"
        if not direct and platform == "douyin":
            key = "DOUYIN_BROWSER_POLL_TIMEOUT"
        with (
            patch(f"finintel.collection.live_poll.{key}", 0.02),
            patch.object(poll, "current", AsyncMock()),
            patch.object(poll, "observe", AsyncMock(side_effect=blocked)),
            patch.object(poll, "save", AsyncMock(return_value=None)) as save,
        ):
            await poll.poll(Mock(spec=PlatformAccount))
            assert cancelled.is_set()
            save.assert_awaited_once()
            assert save.await_args is not None
            assert save.await_args.args[1].status == "UNKNOWN"
            assert save.await_args.args[2] == "ERROR"
            assert save.await_args.kwargs["verified"] is None
            assert save.await_args.kwargs["diagnostic"] == "NAV_TIMEOUT"

    asyncio.run(asyncio.wait_for(exercise(), 1))


@pytest.mark.parametrize("mode", ["handoff", "render", "poll", "cancel"])
def test_verification_timeout_keeps_reason_and_cancellation(mode: str) -> None:
    async def exercise() -> None:
        browser = DouyinSession(Mock(), Path("fixture"))
        ctx, page = Mock(), Mock()
        ctx.new_page = AsyncMock(return_value=page)
        page.route = AsyncMock()
        headers = {"x-vc-bdturing-parameters": "challenge"} if mode == "render" else {}
        page.goto = AsyncMock(return_value=Mock(status=200, headers=headers))
        page.close = AsyncMock()
        observer = Mock(invalid=False, pending=False, first_failure=None)
        observer.challenge_target = AsyncMock(return_value=mode != "render")

        async def probe() -> None:
            async with read_timeout(1 if mode in ("poll", "cancel") else 0.05):
                await browser._visit(ctx, REFERER + "123", ENTER, allow_home=True)

        async def poll() -> None:
            async with read_timeout(0.05 if mode == "poll" else 1):
                await asyncio.create_task(probe())

        with patch("finintel.auth.douyin_session.DouyinScan", return_value=observer):
            owner = asyncio.create_task(poll())
            if mode == "cancel":
                await browser.verification.available.wait()
                owner.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await owner
            else:
                with pytest.raises(VerificationStopped, match="本人验证未完成"):
                    await owner
        page.close.assert_awaited_once()
        assert browser.verification.id is None
        # 下一次普通断网、同一任务的其他读取不继承验证结论。
        with pytest.raises(TimeoutError):
            async with read_timeout(0):
                await asyncio.sleep(0)

    asyncio.run(asyncio.wait_for(exercise(), 2))


@pytest.mark.parametrize(("remaining", "budget"), [(60.0, 45.0), (23.0, 21.0), (20.0, 18.0)])
def test_douyin_browser_uses_only_existing_lease_time(remaining: float, budget: float) -> None:
    async def exercise() -> None:
        sessions = Mock()
        sessions.live_transport_enabled.return_value = False
        sessions.acquire = AsyncMock()
        sessions.remaining.return_value = remaining
        poll = LivePoll(Mock(), sessions, Mock(), "douyin")
        with (
            patch.object(poll, "current", AsyncMock()),
            patch.object(poll, "observe", AsyncMock(side_effect=TimeoutError)),
            patch.object(poll, "save", AsyncMock(return_value=None)),
            patch("finintel.collection.live_poll.read_timeout", wraps=read_timeout) as timed,
        ):
            await poll.poll(Mock(spec=PlatformAccount))
            sessions.acquire.assert_awaited_once_with("douyin", min_remaining=20)
            timed.assert_called_once_with(budget)

    asyncio.run(exercise())
