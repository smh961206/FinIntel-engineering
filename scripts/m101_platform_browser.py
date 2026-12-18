"""用完全离线的 Chrome 上下文验证浏览器适配器。所有响应均由本文件合成。"""

import asyncio

import pytest
from m101_platform_fixture import Fixture, resolve_fixture
from playwright.async_api import Browser, async_playwright

from finintel.auth.browser import BrowserAdapter, OfflineRoute, allowed
from finintel.auth.nickname import VerifiedNickname
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import Verdict
from finintel.auth.scan_failure import ScanBlocked
from finintel.collection.rooms import bilibili_room, douyin_reflow, douyin_status


async def check_navigation(browser: Browser) -> None:
    lookups: list[str] = []
    served: list[str] = []

    async def resolve(host: str) -> tuple[str, ...]:
        lookups.append(host)
        return ("1.1.1.1",) if len(lookups) == 1 else ("127.0.0.1",)

    async def intercept(route: OfflineRoute) -> None:
        served.append(route.url)
        await route.fulfill(content_type="text/html", body="<title>fixture</title>")

    adapter = BrowserAdapter(browser, resolve=resolve, intercept=intercept)
    async with adapter.context("bilibili") as ctx:
        page = await ctx.new_page()
        await page.goto("https://www.bilibili.com/start")
        assert await page.evaluate(
            """async () => fetch('/write', {method:'POST'}).then(() => false, () => true)"""
        )
        assert lookups == ["www.bilibili.com"]
        async with page.expect_event("requestfailed", predicate=lambda r: r.url.endswith("/next")):
            await page.evaluate("location.replace('/next')")
        assert lookups == ["www.bilibili.com", "www.bilibili.com"]
        assert served == ["https://www.bilibili.com/start"]


async def check_scan_pages(browser: Browser) -> None:
    async def page_fixture(route: OfflineRoute) -> None:
        if route.url.endswith("/login"):
            await route.fulfill(
                content_type="text/html; charset=utf-8",
                body=('<div class="login-scan__qrcode"><canvas width="140"></canvas></div>'),
            )
        else:
            await route.fulfill(
                content_type="text/html; charset=utf-8",
                body=('<div>请完成下列验证</div><canvas width="300" height="150"></canvas>'),
            )

    adapter = BrowserAdapter(browser, resolve=resolve_fixture, intercept=page_fixture)
    ready = asyncio.Event()
    task = asyncio.create_task(adapter.scan("bilibili", lambda _: ready.set()))
    try:
        await asyncio.wait_for(ready.wait(), 10)
        page = browser.contexts[0].pages[0]
        await page.evaluate("""() => {
            document.cookie='SESSDATA=fixture; Domain=.bilibili.com; Path=/; Secure';
            document.querySelector('.login-scan__qrcode').remove();
        }""")
        assert await asyncio.wait_for(task, 5)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    with pytest.raises(ScanBlocked, match=r"^SCAN_CHALLENGE$"):
        await asyncio.wait_for(adapter.scan("douyin", lambda _: pytest.fail("不得展示验证画布")), 5)
    assert not browser.contexts


async def check() -> None:
    fixture = Fixture()
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            await check_navigation(browser)
            await check_scan_pages(browser)
            adapter = BrowserAdapter(browser, resolve=resolve_fixture, intercept=fixture.intercept)
            platforms: tuple[Platform, ...] = ("bilibili", "douyin")
            for platform in platforms:
                images: list[bytes] = []
                ready = asyncio.Event()

                def publish(
                    png: bytes | None,
                    images: list[bytes] = images,
                    ready: asyncio.Event = ready,
                ) -> None:
                    if png is None:
                        return
                    images.append(png)
                    ready.set()

                task = asyncio.create_task(adapter.scan(platform, publish))
                print("正在检查", platform, flush=True)
                async with asyncio.timeout(12):
                    while not ready.is_set():
                        if task.done():
                            await task
                        await asyncio.sleep(0.05)
                await browser.contexts[0].add_cookies(
                    [
                        {
                            "name": "SESSDATA" if platform == "bilibili" else "sessionid",
                            "value": "fixture",
                            "domain": "." + platform + ".com",
                            "path": "/",
                            "secure": True,
                        }
                    ]
                )
                state = await asyncio.wait_for(task, 5)
                assert images
                assert images[0].startswith(b"\x89PNG")
                assert not browser.contexts
                assert await adapter.verify(platform, state) == VerifiedNickname("小***明")

                if platform == "bilibili":
                    assert await adapter.avatar_source(platform, "91", None, state) == (
                        "https://i0.hdslb.com/bfs/face/" + "a" * 40 + ".jpg",
                        {"nickname": "海风财经"},
                    )
                else:
                    assert await adapter.avatar_source(platform, "test-user", "88", state) == (
                        "https://p3.douyinpic.com/aweme/100x100/exampleavatar.jpg",
                        {"nickname": "小天明", "unique_id": "sea.77"},
                    )
                    with pytest.raises(LookupError):
                        await adapter.avatar_source(platform, "test-user", "89", state)
                thumbnail = await adapter.thumbnail(platform, "image/png", images[0])
                assert thumbnail[16:24] == (128).to_bytes(4, "big") * 2
                assert not browser.contexts

                async def mixed(host: str) -> tuple[str, ...]:
                    return ("1.1.1.1", "::1")

                before = fixture.paths.copy()
                blocked = BrowserAdapter(browser, resolve=mixed, intercept=fixture.intercept)
                assert await blocked.verify(platform, state) == Verdict.UNKNOWN
                assert fixture.paths == before
                assert not browser.contexts
                if platform == "bilibili":
                    identity = await adapter.profile_identity(platform, "91", state)
                    assert identity.uid == "91"
                    assert identity.bilibili_candidate == "123"
                    start = len(fixture.paths)
                    room_data = await adapter.bilibili_room(identity.bilibili_candidate, state)
                    assert bilibili_room(room_data, "91").binding == "123"
                    with pytest.raises(ValueError, match="无效 B站房间号"):
                        await adapter.bilibili_room("123&other=1", state)
                    assert fixture.paths[start:] == ["/room/v1/Room/get_info"]
                    fixture.expired = True
                    assert await adapter.verify(platform, state) == Verdict.EXPIRED
                    assert await adapter.verify("douyin", state) == Verdict.UNKNOWN
                else:
                    assert await adapter.user_id(platform, "test-user", state) == "88"
                    with pytest.raises(OSError, match="未确认"):
                        await adapter.user_id(platform, "wrong", state)
                    status = douyin_status(await adapter.douyin_status("88", state), "88")
                    assert status.provider_room_id == "111"
                    flow = await adapter.douyin_reflow("111", "test-user", state)
                    assert douyin_reflow(flow, "test-user", "111").binding == "222"
                    fixture.broken = True
                    assert await adapter.verify(platform, state) == Verdict.UNKNOWN
                assert not browser.contexts
            assert "/outside" not in fixture.paths
            assert not allowed("douyin", "https://www.douyin.com.invalid/")
            assert not allowed("bilibili", "http://www.bilibili.com/")
            shown = asyncio.Event()
            task = asyncio.create_task(adapter.scan("bilibili", lambda _: shown.set()))
            await asyncio.wait_for(shown.wait(), 12)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not browser.contexts
            print("通过：双平台合成扫码、复验、身份与房间核对、异常分流、来源隔离和取消清理")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(check())
