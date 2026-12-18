"""M1-01 扫码发布负向检查。只在临时上下文中使用合成页面和测试二维码。"""

import asyncio
import base64
import struct
import zlib
from unittest.mock import patch

import pytest
from m101_display_probe import HTML
from m101_platform_fixture import QR_HTML, qr_fixture, resolve_fixture
from playwright.async_api import Browser, Locator, Page, async_playwright

from finintel.auth.browser import LOGIN, BrowserAdapter, OfflineRoute
from finintel.auth.douyin_scan import QR
from finintel.auth.scan_failure import ScanBlocked


def blank() -> str:
    # 复用样本灰度 PNG 的头部，替换为纯白像素。
    png = base64.b64decode(qr_fixture())
    data = zlib.compress((b"\0" + b"\xff" * 116) * 116)
    chunk = b"IDAT" + data
    raw = (
        png[:33]
        + struct.pack(">I", len(data))
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
        + png[-12:]
    )
    return base64.b64encode(raw).decode()


async def exercise(browser: Browser, case: str) -> None:
    changes: list[bytes | None] = []
    requests = 0
    html = QR_HTML
    if case == "original":
        html = HTML.replace("<details>", "<details open>")
    if case in ("full", "partial", "transparent"):
        width = "100%" if case != "partial" else "24px"
        opacity = "0.15" if case == "transparent" else "1"
        css = f"""<style>body::after {{content:''; position:fixed; inset:0;
        width:{width}; background:black; opacity:{opacity}; pointer-events:none}}</style>"""
        html = html.replace("<script>", css + "<script>")
    if case == "mismatch":
        html = html.replace("+ data.qrcode", f"+ '{qr_fixture(True)}'")
    if case == "duplicate":
        html = html.replace("replaceChildren(img)", "replaceChildren(img,img.cloneNode())")

    async def fixture(route: OfflineRoute) -> None:
        nonlocal requests
        if route.url == LOGIN["douyin"]:
            await route.fulfill(body=html, content_type="text/html; charset=utf-8")
        elif route.url == QR:
            requests += 1
            await route.fulfill(
                json={
                    "message": "error" if case == "error" else "success",
                    "data": {"qrcode": blank() if case == "blank" else qr_fixture(requests > 1)},
                }
            )
        else:
            await route.abort()

    adapter = BrowserAdapter(browser, resolve=resolve_fixture, intercept=fixture)
    task = asyncio.create_task(adapter.scan("douyin", changes.append))

    async def until_count(n: int) -> None:
        async with asyncio.timeout(6):
            while len(changes) < n:
                if task.done():
                    await task
                    raise AssertionError("未发布即完成")
                await asyncio.sleep(0.02)

    try:
        if case == "race":
            screenshot = Locator.screenshot

            async def change_after_capture(locator: Locator, **options: float) -> bytes:
                png = await screenshot(locator, timeout=options["timeout"])
                if locator.page.url == LOGIN["douyin"]:
                    await locator.page.evaluate(
                        "document.body.insertAdjacentHTML('beforeend','<p>请完成下列验证</p>')"
                    )
                return png

            with (
                patch.object(Locator, "screenshot", change_after_capture),
                pytest.raises(ScanBlocked, match=r"^SCAN_CHALLENGE$"),
            ):
                await asyncio.wait_for(task, 6)
            assert not changes
            return
        if case in {
            "blank",
            "original",
            "full",
            "partial",
            "transparent",
            "mismatch",
            "error",
            "duplicate",
        }:
            with pytest.raises(ScanBlocked, match=r"^SCAN_QR_REJECTED$"):
                await asyncio.wait_for(task, 6)
            assert not changes
            return
        await until_count(1)
        first = changes[0]
        assert first
        assert first.startswith(b"\x89PNG")
        page: Page = browser.contexts[0].pages[0]
        if case == "rotate":
            await page.evaluate("refresh()")
            await until_count(3)
            assert changes[1] is None
            assert changes[2]
            assert changes[2] != first
        elif case == "hidden":
            await page.evaluate("document.querySelector('img').remove()")
            await until_count(2)
            assert changes[-1] is None
            assert not task.done()
        elif case == "late":
            await page.evaluate("""() => {
                document.cookie='sessionid=fixture; Path=/; Secure';
                document.body.insertAdjacentHTML('beforeend','<p>请完成下列验证</p>');
            }""")
            with pytest.raises(ScanBlocked, match=r"^SCAN_CHALLENGE$"):
                await asyncio.wait_for(task, 6)
            assert changes == [first, None]
            return
        elif case == "overlay":
            await page.evaluate("""() => {
                document.body.insertAdjacentHTML('beforeend',
                  '<div style="position:fixed;inset:0;background:red;pointer-events:none"></div>');
            }""")
            with pytest.raises(ScanBlocked, match=r"^SCAN_QR_REJECTED$"):
                await asyncio.wait_for(task, 6)
            assert changes == [first, None]
            return
        await page.evaluate("document.cookie='sessionid=fixture; Path=/; Secure'")
        assert await asyncio.wait_for(task, 6)
        assert changes[-1] is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def main() -> None:
    if not __debug__:
        raise RuntimeError("测试需要启用断言")
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chrome", chromium_sandbox=True, args=["--host-resolver-rules=MAP * ~NOTFOUND"]
        )
        try:
            for case in (
                "original",
                "race",
                "blank",
                "full",
                "partial",
                "transparent",
                "mismatch",
                "error",
                "duplicate",
                "rotate",
                "hidden",
                "late",
                "overlay",
            ):
                await exercise(browser, case)
                assert not browser.contexts
                print("通过", case, flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
