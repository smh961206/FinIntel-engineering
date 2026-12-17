"""M1-01 临时 Collector 内运行。默认只用合成响应，真实单次模式须单独授权。"""

import asyncio
import json
import sys
from pathlib import Path

from m101_platform_fixture import QR_HTML, qr_fixture, resolve_fixture
from m101_sandbox import check
from playwright.async_api import Browser, Error, Response, async_playwright

from finintel.auth.browser import BrowserAdapter, OfflineRoute
from finintel.auth.douyin_scan import LOGIN, PREFIX, QR, DouyinScan


class StopProbe(Exception):
    """首张重绘图通过后立即结束，不等待扫码。"""


async def probe(browser: Browser, case: str) -> str:
    async def fixture(route: OfflineRoute) -> None:
        if route.url == LOGIN:
            html = {
                "frame_attached": "<iframe hidden></iframe>",
                "navigation": "<script>history.replaceState({},'', '?test')</script>",
                "multiple_candidates": '<img aria-label="二维码">' * 2,
                "challenge": "<p>请完成下列验证</p>",
            }.get(case, QR_HTML)
            if case == "prefixed":
                html = html.replace("'data:image/png;base64,' + ", "")
            await route.fulfill(body=html, content_type="text/html; charset=utf-8")
        elif route.url == QR:
            value = (PREFIX if case == "prefixed" else "") + qr_fixture()
            if case == "response_format":
                await route.fulfill(json={"message": "error", "data": {"qrcode": value}})
            else:
                await route.fulfill(json={"message": "success", "data": {"qrcode": value}})
        else:
            await route.abort()

    def stop(image: bytes | None) -> None:
        if image:
            raise StopProbe

    def observe(response: Response) -> None:
        path = response.url.split("?")[0]
        if path == LOGIN:
            flags["main_http"] = response.status
        if path == QR:
            flags["qr_http"] = response.status

    flags: dict[str, object] = {}
    if case == "live":
        adapter = BrowserAdapter(
            browser, resolve=None, intercept=Path("/run/finintel-egress/egress.sock")
        )
    else:
        adapter = BrowserAdapter(browser, resolve=resolve_fixture, intercept=fixture)
    async with adapter.context("douyin") as ctx:
        page = await ctx.new_page()
        page.on("response", observe)
        scan = DouyinScan(page, stop)
        try:
            async with asyncio.timeout(25):
                await scan.run(browser)
            raise RuntimeError
        except StopProbe:
            outcome = "matched"
        except (Error, OSError, TimeoutError):
            outcome = scan.first_failure or "unclassified"
        if page.url != LOGIN:
            flags["main_location"] = (
                "query_or_fragment" if page.url.startswith((LOGIN + "?", LOGIN + "#")) else "other"
            )
        if len(page.frames) > 1:
            flags["frame_kind"] = (
                "blank" if page.frames[1].url in ("", "about:blank") else "nonblank"
            )
        flags.update(
            result=outcome,
            qr_requested=scan.request is not None,
            child_frame=len(page.frames) > 1,
            redrawn=scan.expected is not None,
        )
    assert not browser.contexts
    print(json.dumps(flags), flush=True)
    return outcome


async def main() -> int:
    if sys.argv[1:] not in ([], ["--live-once"]):
        return 1
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chromium", chromium_sandbox=True)
        try:
            warm = await browser.new_page(offline=True)
            await warm.goto("about:blank")
            check()
            await warm.close()
            if sys.argv[1:]:
                return 0 if await probe(browser, "live") == "matched" else 2
            for case in (
                "frame_attached",
                "navigation",
                "multiple_candidates",
                "challenge",
                "response_format",
                "raw",
                "prefixed",
            ):
                expected = "matched" if case in ("raw", "prefixed") else case
                assert await probe(browser, case) == expected
            return 0
        finally:
            await browser.close()


if __name__ == "__main__":
    try:
        result = asyncio.run(main())
    except Exception:
        sys.exit("诊断未完成")
    sys.exit(result)
