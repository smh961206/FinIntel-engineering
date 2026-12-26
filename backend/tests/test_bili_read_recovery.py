"""合成 B 站授权浏览器，不启动进程或访问平台。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from playwright.async_api import Error
from playwright.async_api import TimeoutError as BrowserTimeout

from finintel.auth.browser import BrowserAdapter
from finintel.auth.live_endpoints import BILI_IDENTITY_ENDPOINT, ROOM_ENDPOINT
from finintel.auth.platform_sessions import SessionBlocked, Verdict
from finintel.auth.poll_errors import Limited, PollTemporary
from finintel.auth.read_timeouts import BILIBILI_PLAY_TIMEOUT, BILIBILI_READ_TIMEOUT

STATE = json.dumps(
    {
        "cookies": [
            {"name": "SESSDATA", "value": "fixture", "domain": ".bilibili.com", "path": "/"}
        ],
        "origins": [
            {
                "origin": "https://passport.bilibili.com",
                "localStorage": [{"name": "x", "value": "y"}],
            }
        ],
    }
).encode()
ROOM = ROOM_ENDPOINT + "?room_id=12345"
PAYLOAD = {"code": 0, "data": {"isLogin": True, "mid": 12345}}


def _browser(url: str, status: int = 200) -> tuple[Mock, Mock, Mock]:
    reply = Mock(
        status=status,
        request=Mock(redirected_from=None),
        headers={"retry-after": "123"},
        json=AsyncMock(return_value=PAYLOAD),
    )
    page = Mock(url=url, goto=AsyncMock(return_value=reply))
    ctx = Mock(
        new_page=AsyncMock(return_value=page),
        route=AsyncMock(),
        route_web_socket=AsyncMock(),
        request=Mock(get=AsyncMock(return_value=reply)),
        close=AsyncMock(),
    )
    return Mock(new_context=AsyncMock(return_value=ctx)), ctx, page


@pytest.mark.parametrize(
    "url",
    [BILI_IDENTITY_ENDPOINT, ROOM, "https://space.bilibili.com/12345", ROOM_ENDPOINT + "_other"],
)
def test_only_official_json_navigation_skips_origin_restore(url: str) -> None:
    browser, ctx, page = _browser(url)
    adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
    assert asyncio.run(adapter._get("bilibili", STATE, url)) == PAYLOAD
    expected = json.loads(STATE)
    if url in (BILI_IDENTITY_ENDPOINT, ROOM):
        expected["origins"] = []
    assert browser.new_context.await_args.kwargs == {
        "storage_state": expected,
        "offline": True,
        "service_workers": "block",
        "accept_downloads": False,
    }
    ctx.route.assert_awaited_once()
    ctx.route_web_socket.assert_awaited_once()
    ctx.set_default_timeout.assert_called_once_with(BILIBILI_READ_TIMEOUT * 1000)
    page.goto.assert_awaited_once_with(url, wait_until="domcontentloaded")
    ctx.close.assert_awaited_once()


@pytest.mark.parametrize("url", [BILI_IDENTITY_ENDPOINT, ROOM])
def test_json_navigation_validates_origins_before_discarding(url: str) -> None:
    browser, _, _ = _browser(url)
    adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
    invalid = STATE.replace(b"passport.bilibili.com", b"other.invalid")
    with pytest.raises(OSError, match="平台浏览器响应不可用"):
        asyncio.run(adapter._get("bilibili", invalid, url))
    browser.new_context.assert_not_awaited()


@pytest.mark.parametrize("status", [200, 401, 403, 429])
def test_identity_survives_cleanup_failure(status: int, caplog: pytest.LogCaptureFixture) -> None:
    browser, ctx, _ = _browser(BILI_IDENTITY_ENDPOINT, status)
    ctx.close.side_effect = Error("fixture-secret")
    adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
    if status == 429:
        with pytest.raises(Limited) as limited:
            asyncio.run(adapter.verify("bilibili", STATE))
        assert limited.value.delay == 123
    else:
        expected = {200: Verdict.VALID, 401: Verdict.EXPIRED, 403: Verdict.PERMISSION_DENIED}
        assert asyncio.run(adapter.verify("bilibili", STATE)) is expected[status]
    assert "bili_read kind=identity stage=close outcome=failed" in caplog.text
    assert "fixture" not in caplog.text


@pytest.mark.parametrize("backup", [True, False])
def test_play_timeout_records_stage_without_request(
    backup: bool, caplog: pytest.LogCaptureFixture
) -> None:
    browser, ctx, _ = _browser(ROOM)
    adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
    read = adapter.play_backup if backup else adapter.play_status
    ctx.request.get.side_effect = BrowserTimeout("secret " + ROOM)
    with patch("finintel.auth.browser.browser_proxy"), pytest.raises(PollTemporary) as failure:
        asyncio.run(read("12345", STATE))
    assert failure.value.reason == "NO_RESPONSE"
    assert ctx.request.get.await_args.kwargs["timeout"] == BILIBILI_PLAY_TIMEOUT * 1000
    kind = "play_backup" if backup else "play_info"
    assert f"bili_read kind={kind} stage=response outcome=timeout" in caplog.text
    assert "secret" not in caplog.text
    assert "12345" not in caplog.text
    ctx.close.assert_awaited_once()


def test_play_refusal_wins_over_cleanup_error() -> None:
    browser, ctx, _ = _browser(ROOM, 403)
    ctx.close.side_effect = BrowserTimeout("fixture")
    adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
    with (
        patch("finintel.auth.browser.browser_proxy"),
        pytest.raises(SessionBlocked, match="PERMISSION_DENIED"),
    ):
        asyncio.run(adapter.play_status("12345", STATE))


@pytest.mark.parametrize("kind", ["identity", "room", "play_status", "play_backup"])
@pytest.mark.parametrize("status", [200, 429])
def test_completed_json_does_not_expire_while_closing(kind: str, status: int) -> None:
    async def exercise() -> None:
        url = BILI_IDENTITY_ENDPOINT if kind == "identity" else ROOM
        browser, ctx, _ = _browser(url, status)
        adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
        release = asyncio.Event()
        ctx.close.side_effect = release.wait
        try:
            async with asyncio.timeout(0.5):
                with patch("finintel.auth.browser.browser_proxy"):
                    if kind in ("identity", "room"):
                        read = adapter._get("bilibili", STATE, url)
                    else:
                        play = adapter.play_status if kind == "play_status" else adapter.play_backup
                        read = play("12345", STATE)
                    if status == 429:
                        with pytest.raises(Limited) as caught:
                            await read
                        assert caught.value.delay == 123
                    else:
                        assert await read == PAYLOAD
                ctx.close.assert_awaited_once()
        finally:
            release.set()
            await adapter.drain_reads()

    asyncio.run(exercise())


def test_burst_bounds_outstanding_contexts_and_never_reuses_retired_routes() -> None:
    async def exercise() -> None:
        release = asyncio.Event()
        contexts: list[Mock] = []
        peak = active = 0

        async def slow_close() -> None:
            nonlocal active
            await release.wait()
            active -= 1

        async def create(**_: object) -> Mock:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            _, ctx, _page = _browser(ROOM)
            ctx.close.side_effect = slow_close
            contexts.append(ctx)
            await asyncio.sleep(0)
            return ctx

        browser = Mock(new_context=AsyncMock(side_effect=create))
        adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
        async with asyncio.timeout(4):
            batch = [asyncio.create_task(adapter.bilibili_room("12345", STATE)) for _ in range(32)]
            assert await asyncio.gather(*batch[:8]) == [PAYLOAD] * 8
            assert active == 8
            assert all(not task.done() for task in batch[8:])
            batch[8].cancel()
            with pytest.raises(asyncio.CancelledError):
                await batch[8]
            route = Mock(abort=AsyncMock())
            await contexts[0].route.await_args.args[1](route)
            route.abort.assert_awaited_once()
            release.set()
            assert await asyncio.gather(*batch[9:]) == [PAYLOAD] * 23
            await adapter.drain_reads()
        assert len(contexts) == 31
        assert (peak, active) == (8, 0)
        for ctx in contexts:
            ctx.close.assert_awaited_once()

    asyncio.run(exercise())


def test_interrupted_body_never_becomes_a_completed_room() -> None:
    async def exercise() -> None:
        browser, ctx, page = _browser(ROOM)
        adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
        reading, release = asyncio.Event(), asyncio.Event()

        async def body() -> None:
            reading.set()
            await asyncio.Future[None]()

        page.goto.return_value.json.side_effect = body
        ctx.close.side_effect = release.wait
        async with asyncio.timeout(2):
            task = asyncio.create_task(adapter.bilibili_room("12345", STATE))
            await reading.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            ctx.close.assert_awaited_once()
            release.set()
            await adapter.drain_reads()

    asyncio.run(exercise())


def test_room_slow_context_and_cancelled_navigation_are_distinct(
    caplog: pytest.LogCaptureFixture,
) -> None:
    browser, ctx, page = _browser(ROOM)
    adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
    page.goto.side_effect = asyncio.CancelledError
    ctx.close.side_effect = Error("fixture-secret")
    with (
        patch("finintel.auth.browser.monotonic", side_effect=[0, 3, 3, 3, 3, 8, 8, 8]),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(adapter.bilibili_room("12345", STATE))
    assert "kind=room stage=context outcome=ok elapsed_ms=3000" in caplog.text
    assert "kind=room stage=response outcome=cancelled elapsed_ms=5000" in caplog.text
    assert "timeout" not in caplog.text
    assert "fixture" not in caplog.text
    ctx.close.assert_awaited_once()
