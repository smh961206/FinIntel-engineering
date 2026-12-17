"""macOS 离线实验。窗口控制仅通过 Playwright 私有管道和本机前台进程检查。"""

import asyncio
import ctypes
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from m101_manual_window import URL, exclusive
from m101_window_lease import Lease, controller
from playwright.async_api import Browser, CDPSession, Error, Page, Route, async_playwright

STEPS = ("开始离线演练", "模拟扫码", "完成演练")
PATHS = ("start", "scan", "again", "done")
STOP = "窗口或导航检查失败，已终止"
FINISH = "演练结束，未授权"


def foreground(pid: int) -> bool:
    carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    serial = (ctypes.c_uint32 * 2)()
    current = ctypes.c_int()
    return (
        pid > 0
        and carbon.GetFrontProcess(serial) == 0
        and carbon.GetProcessPID(serial, ctypes.byref(current)) == 0
        and current.value == pid
    )


def fixture(index: int) -> str:
    link = ""
    if index < len(STEPS):
        link = f'<a href="/{PATHS[index + 1]}">{STEPS[index]}</a>'
    note = (
        "仅测试窗口切换，无需账号或手机。",
        "模拟二维码占位，无需扫码。",
        "已切换页面，旧占位图已移除。",
        "未保存授权。",
    )[index]
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <title>FinIntel 离线窗口演练</title><style>
    body{{background:#eef3f8;color:#15304a;font:18px system-ui}}
    main{{margin:18vh auto;width:min(80%,500px);padding:40px;background:white;border-radius:18px}}
    a{{display:inline-block;background:#176957;color:white;padding:12px 20px;
    border-radius:8px;text-decoration:none;margin-right:10px}}a:last-child{{background:#44586a}}
    </style><main>FinIntel · 无脚本离线演练
    <h2>{note}</h2><p>取消、切换应用或退出全屏将结束演练。</p>
    {link}<a href="/cancel">取消</a></main></html>"""


async def visible(session: CDPSession, window_id: int, pid: int) -> bool:
    info = await session.send("Browser.getWindowForTarget")
    bounds = info["bounds"]
    if info["windowId"] != window_id or bounds["windowState"] != "fullscreen":
        return False
    viewport = (await session.send("Page.getLayoutMetrics"))["cssLayoutViewport"]
    return (
        viewport["clientWidth"] == bounds["width"]
        and viewport["clientHeight"] == bounds["height"]
        and foreground(pid)
    )


class Trial:
    def __init__(
        self,
        page: Page,
        session: CDPSession,
        root: CDPSession,
        window_id: int,
        pid: int,
        lease: Lease,
        child: asyncio.subprocess.Process,
    ):
        self.lease = lease
        self.child = child
        self.check_lock = asyncio.Lock()
        self.root = root
        self.page = page
        self.session = session
        self.window_id = window_id
        self.pid = pid
        self.failed = False
        self.index = -1

    def deny(self, *_: object) -> None:
        self.failed = True
        self.lease.revoke()

    async def renew(self) -> bool:
        async with self.check_lock:
            return await self.lease.check(self.child)

    async def valid(self) -> bool:
        return (
            not self.failed
            and await self.renew()
            and await visible(self.session, self.window_id, self.pid)
            and self.lease.active()
            and self.page.context.pages == [self.page]
            and not self.failed
        )

    async def serve(self, route: Route) -> None:
        req = route.request
        index = self.index + 1
        if (
            index >= len(PATHS)
            or req.url != URL + PATHS[index]
            or req.method != "GET"
            or req.resource_type != "document"
            or req.frame != self.page.main_frame
            or req.redirected_from is not None
            or not await self.renew()
            or not foreground(self.pid)
            or (await self.root.send("Browser.getWindowBounds", {"windowId": self.window_id}))[
                "bounds"
            ]["windowState"]
            != "fullscreen"
            or not self.lease.active()
            or self.failed
            or self.index + 1 != index
        ):
            self.deny()
            await route.abort()
            return
        self.index = index
        await route.fulfill(
            content_type="text/html; charset=utf-8",
            body=fixture(index),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
                    "form-action 'none'; frame-ancestors 'none'"
                ),
            },
        )

    async def watch(self) -> str:
        while True:
            async with asyncio.timeout(2):
                if not await self.valid():
                    break
            if self.index == len(PATHS) - 1 and self.page.url == URL + PATHS[-1]:
                await self.page.wait_for_load_state()
                if await self.valid() and self.page.url == URL + PATHS[-1]:
                    return FINISH
                break
            await asyncio.sleep(0.1)
        return STOP


@asynccontextmanager
async def trial(browser: Browser) -> AsyncIterator[Trial]:
    lease = Lease(300)
    async with controller(lease) as child, owned_window(browser, lease, child) as guard:
        yield guard


@asynccontextmanager
async def owned_window(
    browser: Browser, lease: Lease, child: asyncio.subprocess.Process
) -> AsyncIterator[Trial]:
    root = await browser.new_browser_cdp_session()
    ctx = await browser.new_context(
        offline=True,
        no_viewport=True,
        java_script_enabled=False,
        accept_downloads=False,
        service_workers="block",
    )
    try:
        processes = (await root.send("SystemInfo.getProcessInfo"))["processInfo"]
        (pid,) = [int(p["id"]) for p in processes if p["type"] == "browser"]
        page = await ctx.new_page()
        session = await ctx.new_cdp_session(page)
        wid = (await session.send("Browser.getWindowForTarget"))["windowId"]
        guard = Trial(page, session, root, wid, pid, lease, child)
        ctx.on("page", guard.deny)
        page.on("frameattached", guard.deny)
        page.on("close", guard.deny)
        page.on("crash", guard.deny)
        page.on(
            "framenavigated",
            lambda frame: (
                guard.deny() if guard.index < 0 or frame.url != URL + PATHS[guard.index] else None
            ),
        )
        await ctx.route("**/*", guard.serve)
        await ctx.route_web_socket("**/*", lambda socket: socket.close())
        await session.send(
            "Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "fullscreen"}}
        )
        async with asyncio.timeout(8):
            stable = 0
            while stable < 10:
                stable = stable + 1 if await guard.valid() else 0
                if guard.failed or lease.revoked:
                    raise RuntimeError(STOP)
                await asyncio.sleep(0.1)
            await page.goto(URL + PATHS[0])
        yield guard
    finally:
        lease.revoke()
        await ctx.close()
        await root.detach()


async def main() -> int:
    async with async_playwright_context() as browser:
        try:
            async with asyncio.timeout(300), trial(browser) as guard:
                result = await guard.watch()
        except (TimeoutError, Error, RuntimeError):
            result = STOP
        print(result)
        return 0 if result == FINISH else 1


@asynccontextmanager
async def async_playwright_context() -> AsyncIterator[Browser]:
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chrome",
            chromium_sandbox=True,
            headless=False,
            args=["--host-resolver-rules=MAP * ~NOTFOUND"],
        )
        try:
            yield browser
        finally:
            await browser.close()


if __name__ == "__main__":
    try:
        with exclusive():
            raise SystemExit(asyncio.run(main()))
    except BlockingIOError:
        raise SystemExit("已有离线演练窗口") from None
