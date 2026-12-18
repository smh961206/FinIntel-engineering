"""仅在本机合成页面演练窗口交接。无外部地址、授权存储或网络出口。"""

import asyncio
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from m101_external_window import async_playwright_context, foreground
from m101_manual_window import exclusive
from m101_platform_fixture import QR_HTML, qr_fixture
from m101_window_lease import Lease, controller
from playwright.async_api import Browser, CDPSession, Error, Page, Route

from finintel.auth.douyin_scan import LOGIN, QR, DouyinScan

STOP = "交接已终止，未保存授权"
HTML = (
    QR_HTML.replace('addEventListener("DOMContentLoaded", refresh);', "")
    + """
<title>FinIntel 离线验证演练</title>
<style>
body{font:18px system-ui;color:#183451;background:#eef4fa;margin:10vh auto;width:480px}
body:has(img){margin:0;background:white}img{display:block}
main{padding:32px;border-radius:22px;background:white}
button{border:0;background:#12695e;color:white;padding:14px;border-radius:9px;font:inherit}
button+button{color:#183451;background:#edf1f6}
</style>
<main><small>FinIntel · 仅限离线演练</small>
<h2>请完成下列验证</h2><p>模拟本人操作。无需手机或任何账号信息。</p>
<button id="finish">完成模拟验证</button> <button id="cancel">取消</button></main>
<script>
const challenge = document.querySelector('main');
document.querySelector('#finish').onclick = e => {
    if (e.isTrusted) document.body.replaceChildren('模拟验证已结束');
};
document.querySelector('#cancel').onclick = e => {
    if (e.isTrusted) document.body.replaceChildren('已取消');
};
</script>"""
)


class Handoff:
    def __init__(self, page: Page, session: CDPSession, wid: int, pid: int, checker: Path):
        self.page = page
        self.session = session
        self.wid = wid
        self.pid = pid
        self.checker = checker
        self.native_id: int | None = None
        self.lease = Lease(90)
        self.visible = asyncio.Event()
        self.second_visible = asyncio.Event()
        self.released = False
        self.published = False
        self.ended = False
        self.scan = DouyinScan(page, self.publish)

    def isolated(self) -> bool:
        ctx = self.page.context
        browser = ctx.browser
        return (
            not self.ended
            and browser is not None
            and browser.is_connected()
            and browser.contexts == [ctx]
            and ctx.pages == [self.page]
            and not self.scan.invalid
        )

    def publish(self, image: bytes | None) -> None:
        if image is not None and (
            not self.released or not self.lease.revoked or not self.isolated()
        ):
            raise RuntimeError(STOP)
        self.published = bool(image)

    async def fixture(self, route: Route) -> None:
        req = route.request
        if req.method == "GET" and req.frame == self.page.main_frame:
            if req.url == LOGIN and not self.scan.navigations:
                await route.fulfill(body=HTML, content_type="text/html; charset=utf-8")
                return
            if req.url == QR and self.released:
                await route.fulfill(json={"message": "success", "data": {"qrcode": qr_fixture()}})
                return
        self.scan.invalidate("unexpected_route")
        await route.abort()

    async def state(self) -> str:
        info = await self.session.send("Browser.getWindowForTarget")
        if info["windowId"] != self.wid or not self.isolated():
            self.scan.invalidate("window_identity")
            raise RuntimeError(STOP)
        return str(info["bounds"]["windowState"])

    async def unobstructed(self) -> None:
        proc = await asyncio.create_subprocess_exec(
            self.checker,
            str(self.pid),
            "check" if self.native_id is None else f"check={self.native_id}",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 0.7)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode or not out.strip().isdigit():
            if proc.returncode == 6:
                self.scan.invalidate("window_replaced")
            else:
                self.scan.invalidate("occluded" if proc.returncode == 4 else "native_window")
            raise RuntimeError(f"{STOP}，窗口检查退出 {proc.returncode}")
        number = int(out)
        if self.native_id is not None and self.native_id != number:
            self.scan.invalidate("window_replaced")
            raise RuntimeError(STOP)
        self.native_id = number

    async def switch(self, state: str) -> None:
        await self.session.send(
            "Browser.setWindowBounds", {"windowId": self.wid, "bounds": {"windowState": state}}
        )
        activated = False
        async with asyncio.timeout(4):
            while True:
                if await self.state() == state:
                    if state != "normal":
                        return
                    if not activated:
                        await self.page.bring_to_front()
                        activated = True
                    elif foreground(self.pid):
                        return
                await asyncio.sleep(0.05)

    def original(self) -> None:
        self.scan.check_page()
        if self.scan.navigations != 1 or self.scan.pending or not self.scan.document_ready:
            raise RuntimeError(STOP)

    async def manual(self, *, second: bool = False) -> None:
        previous = self.scan.request
        if (previous is not None) != second:
            raise RuntimeError(STOP)
        self.original()
        if not await self.page.get_by_text("请完成下列验证", exact=True).is_visible():
            raise RuntimeError(STOP)
        await self.switch("normal")
        # 等待窗口管理器完成恢复动画，此阶段不接受交接。
        await asyncio.sleep(0.45)
        await self.unobstructed()
        async with controller(self.lease) as child:
            # 任何已观察到的异常都终止本次演练。
            (self.second_visible if second else self.visible).set()
            while True:
                self.original()
                await self.unobstructed()
                if (
                    self.scan.request != previous
                    or not await self.lease.check(child)
                    or await self.state() != "normal"
                    or not foreground(self.pid)
                    or not self.lease.active()
                ):
                    raise RuntimeError(STOP)
                if await self.page.get_by_text("已取消", exact=True).is_visible():
                    raise RuntimeError(STOP)
                if await self.page.get_by_text("模拟验证已结束", exact=True).is_visible():
                    break
                await asyncio.sleep(0.08)
            await self.unobstructed()
            if not foreground(self.pid) or await self.state() != "normal":
                raise RuntimeError(STOP)
            await self.switch("minimized")
            if not await self.lease.check(child):
                raise RuntimeError(STOP)
        self.original()
        await self.scan.guard()
        if self.scan.request != previous or await self.state() != "minimized":
            raise RuntimeError(STOP)
        self.released = True

    async def check_withdrawn(self) -> None:
        if self.published or await self.scan.qr.count():
            raise RuntimeError(STOP)

    async def run(self, clean: Page, *, second: bool = False) -> None:
        try:
            async with asyncio.timeout(90):
                await self.switch("minimized")
                await self.page.goto(LOGIN)
                await self.manual()
                # 只触发合成页面约定的测试事件，不接受任何外部脚本。
                await self.page.evaluate("refresh()")
                self.original()
                await self.scan.inspect(clean)
                self.original()
                if not self.published or await self.state() != "minimized":
                    raise RuntimeError(STOP)
                if second:
                    self.scan.clear()
                    self.released = False
                    deadline = self.lease.deadline
                    self.lease = Lease(90)
                    self.lease.deadline = deadline
                    await self.page.evaluate("document.body.replaceChildren(challenge)")
                    await self.manual(second=True)
                    await self.check_withdrawn()
        finally:
            self.ended = True
            self.lease.revoke()
            self.scan.clear()


@asynccontextmanager
async def window(browser: Browser, checker: Path) -> AsyncIterator[Handoff]:
    root = await browser.new_browser_cdp_session()
    ctx = await browser.new_context(
        offline=True, device_scale_factor=1, service_workers="block", accept_downloads=False
    )
    try:
        processes = (await root.send("SystemInfo.getProcessInfo"))["processInfo"]
        (pid,) = [int(p["id"]) for p in processes if p["type"] == "browser"]
        page = await ctx.new_page()
        session = await ctx.new_cdp_session(page)
        wid = (await session.send("Browser.getWindowForTarget"))["windowId"]
        handoff = Handoff(page, session, wid, pid, checker)
        target = (await session.send("Target.getTargetInfo"))["targetInfo"]["targetId"]

        def created(event: dict[str, dict[str, str]]) -> None:
            info = event["targetInfo"]
            if info["type"] == "page" and info["targetId"] != target:
                handoff.scan.invalidate("extra_target")
                handoff.lease.revoke()

        root.on("Target.targetCreated", created)
        await root.send("Target.setDiscoverTargets", {"discover": True})
        await ctx.route("**/*", handoff.fixture)
        await ctx.route_web_socket("**/*", lambda socket: socket.close())
        yield handoff
    finally:
        await ctx.close()
        await root.detach()


@asynccontextmanager
async def demo() -> AsyncIterator[tuple[Browser, Page, Path]]:
    from playwright.async_api import async_playwright

    with exclusive(), tempfile.TemporaryDirectory(prefix="m101-check-") as temp:
        checker = Path(temp) / "checker"
        compiler = await asyncio.create_subprocess_exec(
            "/usr/bin/swiftc", Path(__file__).with_name("m101_window_check.swift"), "-o", checker
        )
        if await compiler.wait():
            raise RuntimeError(STOP)
        async with async_playwright() as driver:
            renderer = await driver.chromium.launch(
                channel="chrome",
                chromium_sandbox=True,
                args=["--host-resolver-rules=MAP * ~NOTFOUND"],
            )
            try:
                clean = await renderer.new_page(
                    offline=True,
                    java_script_enabled=False,
                    service_workers="block",
                    accept_downloads=False,
                )
                async with async_playwright_context() as browser:
                    yield browser, clean, checker
            finally:
                await renderer.close()


async def main() -> None:
    async with demo() as (browser, clean, checker), window(browser, checker) as handoff:
        await handoff.run(clean, second=True)
    print("已收回窗口并核验合成二维码，未登录。")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (Error, RuntimeError, OSError, TimeoutError):
        raise SystemExit(STOP) from None
