"""单次断网检查，合成验证控件释放后立即在原页面请求测试码。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from m101_platform_fixture import QR_HTML, qr_fixture, resolve_fixture
from playwright.async_api import async_playwright

from finintel.auth.browser import BrowserAdapter, OfflineRoute
from finintel.auth.douyin_scan import LOGIN, QR, DouyinScan
from finintel.auth.handoff import Binding, ManualSession, Pointer


async def check() -> None:
    async def fixture(route: OfflineRoute) -> None:
        if route.url == LOGIN:
            content = QR_HTML.replace('addEventListener("DOMContentLoaded", refresh);', "").replace(
                "<body>",
                '<body><section style="width:340px;height:270px;background:white">'
                '<img hidden src="https://example.invalid/captcha/test?fixture=private">'
                '<iframe hidden src="https://example.invalid/blocked"></iframe>'
                '<div>请完成下列验证</div><button style="width:320px;height:215px" '
                'onmouseup="this.parentNode.remove();refresh()">测试控件</button></section>',
            )
            await route.fulfill(body=content, content_type="text/html; charset=utf-8")
        elif route.url == QR:
            await route.fulfill(json={"message": "success", "data": {"qrcode": qr_fixture()}})
        else:
            await route.abort()

    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chrome", chromium_sandbox=True)
        adapter = BrowserAdapter(browser, resolve=resolve_fixture, intercept=fixture)
        async with adapter.context("douyin") as context, asyncio.timeout(12):
            page = await context.new_page()
            images: list[bytes | None] = []
            manual = ManualSession(
                Binding(owner=uuid4(), proof="a" * 64),
                uuid4(),
                datetime.now(UTC) + timedelta(seconds=15),
                lambda: None,
            )
            scan = DouyinScan(page, images.append, manual=manual)
            task = asyncio.create_task(scan.run(browser))
            try:
                # 首个子文档被拒绝。第二次挂载和移除在同一次定位轮询中发生。
                while not scan.failed:
                    if task.done():
                        await task
                    await asyncio.sleep(0.02)
                await page.locator("iframe").evaluate("f => f.remove()")
                while not scan.locating:
                    if task.done():
                        await task
                    await asyncio.sleep(0.02)
                await page.evaluate("""() => {
                    const child = document.createElement('iframe');
                    document.body.append(child);
                    child.remove();
                    document.querySelector('button').setAttribute('role','slider');
                }""")
                while not manual.active:
                    if task.done():
                        await task
                    await asyncio.sleep(0.05)
                assert scan.location_epoch == 2
                assert not images
                for phase in ("down", "move", "up"):
                    frame = manual.frame()
                    assert frame
                    await manual.send(
                        phase,
                        Pointer(
                            generation=frame.generation,
                            sequence=frame.sequence,
                            phase=phase,
                            x=100,
                            y=48,
                        ),
                    )
                    await asyncio.sleep(0.18)
                while not images:
                    if task.done():
                        await task
                    await asyncio.sleep(0.05)
                assert images[0]
                assert manual.frame() is None
                assert page.url == LOGIN
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await browser.close()


if __name__ == "__main__":
    with patch.object(logging.getLogger("finintel.auth.douyin_scan"), "warning") as warning:
        asyncio.run(check())
        warning.assert_called_once_with(
            "douyin_resource kind=%s group=%s reason=%s",
            "image",
            "challenge_other_captcha_get",
            "origin",
        )
