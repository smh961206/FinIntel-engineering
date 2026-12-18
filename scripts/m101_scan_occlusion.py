"""M1-01 官方原图发布、页面图层隔离和撤图检查。只在临时上下文中使用合成页面和测试二维码。"""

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

LAYERS = (
    "clear_layer",
    "clear_button",
    "logo",
    "fake_logo",
    "logo_edge",
    "logo_inset",
    "wrong_matrix",
)


def layered_html(case: str) -> str:
    # 音符与颜色来自 apps/web/src/components/PlatformLogo.tsx。
    path = "M18 7h4a6 6 0 0 0 6 6v4a10 10 0 0 1-6-2v7a7 7 0 1 1-7.9-6.94v4.12A3 3 0 1 0 18 22Z"
    if case == "fake_logo":
        path = "M9 9h18v18H9Z"
    layers = "".join(
        f'<path fill="{color}" transform="translate({shift} {shift})" d="{path}"/>'
        for color, shift in (("#25F4EE", -1), ("#FE2C55", 1), ("#FFF", 0))
    )
    overlay = f'<svg class="logo" viewBox="0 0 36 36">{layers}</svg>'
    if case == "wrong_matrix":
        overlay = (
            f'<img aria-hidden="true" src="data:image/png;base64,{qr_fixture(True)}" '
            'style="position:absolute;inset:0;width:100%;height:100%;pointer-events:none">'
        ) + overlay
    if case == "logo_edge":
        overlay += (
            '<i style="position:absolute;left:0;top:0;width:1px;height:1px;'
            'background:red;pointer-events:none"></i>'
        )
    if case in {"clear_layer", "clear_button"}:
        tag = "button" if case == "clear_button" else "span"
        overlay = (
            f'<{tag} style="position:absolute;inset:0;width:100%;height:100%;opacity:0"></{tag}>'
        )
    css = """<style>body,img{margin:0;display:block}
        .code{position:relative;width:116px;height:116px}
        .logo{position:absolute;left:44px;top:44px;width:28px;height:28px;
        box-sizing:border-box;background:#161823;border-radius:6px;border:1px solid white}
        </style>"""
    if case == "logo_inset":
        css += """<style>.code img{width:116px;height:116px;box-sizing:border-box;
            padding:5px;background:white}</style>"""
    return QR_HTML.replace("<script>", css + "<script>").replace(
        "document.body.replaceChildren(img);",
        f"""const box = document.createElement("div");
        box.className = "code";
        box.append(img);
        box.insertAdjacentHTML("beforeend", '{overlay}');
        await Promise.all([...box.querySelectorAll("img")].map(image => image.decode()));
        document.body.replaceChildren(box);""",
    )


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
    html = layered_html(case) if case in LAYERS else QR_HTML
    if case == "original":
        html = HTML.replace("<details>", "<details open>")
    if case in {"fractional", "fractional_cover"}:
        # 与接口同一份 PNG，只改变网页声明的 MIME 和显示几何。
        html = html.replace("data:image/png;", "data:image/jpeg;")
        css = """img {position:fixed; left:21.25px; top:14.75px;
            width:155.5px; height:155.5px; image-rendering:pixelated}"""
        if case == "fractional_cover":
            css += """body::after {content:''; position:fixed; left:91px; top:84.5px;
                width:16px; height:16px; background:red; pointer-events:none}"""
        html = html.replace("<script>", f"<style>{css}</style><script>")
    if case == "fade_in":
        html = html.replace(
            "<script>",
            """<style>@keyframes fade {from {opacity:.15} to {opacity:1}}
            img {animation:fade 500ms linear}</style><script>""",
        )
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
                if locator.page.url == "about:blank":
                    official = browser.contexts[0].pages[0]
                    await official.evaluate(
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
        if case in {*LAYERS, "fractional_cover", "full", "partial", "transparent", "fade_in"}:
            plain = await browser.new_page(offline=True, java_script_enabled=False)
            try:
                await plain.set_content(f'<img src="data:image/png;base64,{qr_fixture()}">')
                assert first == await plain.locator("img").screenshot()
                if case in {"logo", "fake_logo", "logo_inset", "wrong_matrix", "full", "partial"}:
                    assert first != await page.locator("img[aria-label]").screenshot()
            finally:
                await plain.close()
        if case == "fractional":
            width, height = struct.unpack(">II", first[16:24])
            assert 64 <= width == height <= 1024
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
            # 遮罩不进发布图。官网撤下原图时仍须撤图。
            assert first != await page.locator("img").screenshot()
            await page.locator("img").evaluate("img => img.remove()")
            await until_count(2)
            assert not task.done()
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
                "fractional",
                "fade_in",
                "fractional_cover",
                *LAYERS,
            ):
                await exercise(browser, case)
                assert not browser.contexts
                print("通过", case, flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
