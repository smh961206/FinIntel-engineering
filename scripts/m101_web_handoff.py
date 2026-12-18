"""断网合成实验。无外部地址参数、凭据、端口或正式授权写入。"""

import asyncio
import base64
import secrets
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

from m101_platform_fixture import QR_HTML, qr_fixture
from playwright.async_api import Browser, Error, Page, Route, async_playwright
from pydantic import ValidationError

from finintel.auth.douyin_scan import LOGIN, PREFIX, QR, DouyinScan
from finintel.auth.handoff import Pointer

PANEL = "https://finintel-demo.invalid/"
SOURCE = (
    QR_HTML.replace('addEventListener("DOMContentLoaded", refresh);', "")
    + """
<style>body{margin:0}button{width:320px;height:96px;background:#105a54;color:white;
font:18px system-ui;border:0;border-radius:12px;position:relative;padding:0}
button:after{content:"";position:absolute;left:var(--x,16px);bottom:10px;
width:5px;height:12px;background:#92eadf;pointer-events:none}</style>
<button>点击或拖动后松开</button>
<script>
document.head.append(document.querySelector("style"));
const button = document.querySelector('button');
let held = false;
button.onpointerdown = e => { if(e.isTrusted && e.button===0) held=true };
button.onpointermove = e => {
  if(held && e.isTrusted) button.style.setProperty('--x',e.offsetX+'px')
};
button.onpointerup = e => {
  if(held && e.isTrusted) { held=false; button.replaceWith('已完成模拟验证') }
};
</script>"""
)
STOP = "操作已终止"


class PanelCancelled(RuntimeError):
    """网页已主动撤图，包括取消、失焦和越界。"""


class Trial:
    panel_url = PANEL
    repeat_qr = False

    def __init__(self, source: Page, panel: Page | None, clean: Page):
        self.source, self._panel, self.clean = source, panel, clean
        self.deadline = time.monotonic() + 90
        self.generation = ""
        self.sequence = 0
        self.next_event = 1
        self.pressed = False
        self.busy = False
        self.png: bytes | None = None
        self.scan = DouyinScan(source, self.publish)
        self.ended = False
        self.requested = False

    def publish(self, png: bytes | None) -> None:
        if png is not None and (self.ended or self.generation or not self.requested):
            raise RuntimeError(STOP)
        self.png = png

    def stop(self, *_: object) -> None:
        self.ended = True
        self.pressed = False
        self.generation = ""
        self.scan.clear()

    @property
    def panel(self) -> Page:
        if self._panel is None:
            raise RuntimeError(STOP)
        return self._panel

    def panel_valid(self) -> bool:
        return self.panel.url == self.panel_url and self.panel.context.pages == [self.panel]

    async def cancelled(self) -> bool:
        return bool(await self.panel.evaluate("ended"))

    def check(self) -> None:
        if (
            self.ended
            or time.monotonic() >= self.deadline
            or self.scan.invalid
            or self.scan.navigations != 1
            or self.scan.pending
            or self.source.url != LOGIN
            or not self.panel_valid()
            or self.source.context.pages != [self.source]
        ):
            self.stop()
            raise RuntimeError(STOP)

    async def fixture(self, route: Route) -> None:
        req = route.request
        if req.method == "GET" and req.frame == self.source.main_frame:
            if req.url == LOGIN and not self.scan.navigations:
                await route.fulfill(body=SOURCE, content_type="text/html; charset=utf-8")
                return
            if req.url == QR and self.requested and not self.generation and not self.ended:
                await route.fulfill(
                    json={
                        "message": "success",
                        "data": {"qrcode": qr_fixture(second=self.sequence == 2)},
                    }
                )
                return
        self.stop()
        await route.abort()

    async def start(self) -> None:
        async def ui(route: Route) -> None:
            if route.request.url == PANEL and self.panel.url == "about:blank":
                await route.fulfill(
                    body=Path(__file__).with_suffix(".html").read_text(),
                    content_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store"},
                )
            else:
                self.stop()
                await route.abort()

        await self.source.context.route("**/*", self.fixture)
        await self.panel.context.route("**/*", ui)
        await self.source.goto(LOGIN)
        await self.panel.goto(PANEL)
        self.panel.context.on("page", self.stop)
        for event in ("frameattached", "framenavigated", "close", "crash"):
            self.panel.on(event, self.stop)
        self.check()

    async def display(self, mode: str, png: bytes | None = None) -> None:
        image = PREFIX + base64.b64encode(png).decode() if png else ""
        await self.panel.evaluate(
            "args => render(...args)", [mode, image, self.generation, self.sequence]
        )

    async def check_size(self) -> None:
        rect = await self.source.locator("button").bounding_box()
        if not rect or rect["width"] != 320 or rect["height"] != 96:
            self.stop()
            raise RuntimeError(STOP)

    async def begin(self) -> None:
        self.check()
        if self.generation:
            raise RuntimeError(STOP)
        self.scan.clear()
        self.requested = False
        await self.display("waiting")
        if self.sequence:
            await self.source.evaluate("document.body.replaceChildren(button)")
        self.generation = secrets.token_hex(16)
        self.sequence += 1
        self.next_event = 1
        await self.check_size()
        frame = await self.source.locator("button").screenshot(timeout=2000)
        self.check()
        await self.display("manual", frame)

    async def accept(self, event: object) -> None:
        self.check()
        if self.busy:
            self.stop()
            raise RuntimeError(STOP)
        self.busy = True
        try:
            await self.dispatch(Pointer.model_validate(event))
        except ValidationError:
            self.stop()
            raise RuntimeError(STOP) from None
        except BaseException:
            self.stop()
            raise
        finally:
            self.busy = False

    async def dispatch(self, event: Pointer) -> None:
        if (
            not secrets.compare_digest(event.generation, self.generation)
            or event.sequence != self.next_event
            or (event.phase == "down") == self.pressed
        ):
            raise RuntimeError(STOP)
        await self.check_size()

        # 固定样本只允许原点处的唯一按钮，移动前后均检查命中对象。
        async def guard() -> None:
            hit = await self.source.evaluate(
                """([x,y]) => {
                    const r = button.getBoundingClientRect();
                    return r.x===0 && r.y===0 && r.width===320 && r.height===96 &&
                      document.elementFromPoint(x,y)===button;
                }""",
                [event.x, event.y],
            )
            if await self.cancelled():
                raise PanelCancelled(STOP)
            if not hit:
                raise RuntimeError(STOP)
            self.check()

        await guard()
        await self.source.mouse.move(event.x, event.y)
        await guard()
        self.next_event += 1
        if event.phase == "down":
            await self.source.mouse.down()
            self.pressed = True
            self.check()
            return
        if event.phase == "move":
            return
        self.pressed = False
        self.generation = ""
        await self.source.mouse.up()
        self.check()
        await self.display("waiting")
        self.check()
        if not await self.source.get_by_text("已完成模拟验证", exact=True).is_visible():
            raise RuntimeError(STOP)
        await self.scan.guard()
        self.check()
        if self.sequence == 1 or (self.repeat_qr and self.sequence == 2):
            self.requested = True
            await self.source.evaluate("refresh()")
            await self.scan.inspect(self.clean)
            self.check()
            if not self.png:
                raise RuntimeError(STOP)
            await self.display("qr", self.png)
        else:
            self.stop()
            await self.display("done")

    async def run(self) -> None:
        try:
            async with asyncio.timeout(90):
                await self.start()
                await self.begin()
                while not self.ended:
                    self.check()
                    event = await self.panel.evaluate("take()")
                    if event == "cancel":
                        break
                    if event == "again" and self.png and self.sequence == 1:
                        await self.begin()
                    elif event is not None:
                        await self.accept(event)
                    await asyncio.sleep(0.015 if self.pressed else 0.06)
        except PanelCancelled:
            return
        except Error:
            if not self.panel.is_closed():
                raise
        finally:
            self.stop()
            # 取消后销毁输入上下文，不能补发可能触发提交的松开事件。
            if not self.source.is_closed():
                await self.source.context.close()
            if not self.panel.is_closed() and self.panel.url == PANEL:
                await self.panel.evaluate("clearPanel()")


async def setup(stack: AsyncExitStack, browser: Browser, ui: Browser) -> Trial:
    async def page(owner: Browser, scripts: bool = True) -> Page:
        ctx = await owner.new_context(
            offline=True,
            accept_downloads=False,
            service_workers="block",
            java_script_enabled=scripts,
        )
        stack.push_async_callback(ctx.close)
        ctx.set_default_timeout(4000)
        await ctx.route_web_socket("**/*", lambda socket: socket.close())
        return await ctx.new_page()

    return Trial(await page(browser), await page(ui), await page(browser, False))


async def main() -> None:
    if sys.argv[1:]:
        raise SystemExit("不接受参数")
    async with async_playwright() as driver, AsyncExitStack() as stack:

        async def launch(headless: bool) -> Browser:
            browser = await driver.chromium.launch(
                channel="chrome",
                chromium_sandbox=True,
                headless=headless,
                args=["--host-resolver-rules=MAP * ~NOTFOUND"],
            )
            stack.push_async_callback(browser.close)
            return browser

        trial = await setup(stack, await launch(True), await launch(False))
        await trial.run()
        if not trial.panel.is_closed():
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
