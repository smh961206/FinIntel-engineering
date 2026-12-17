"""抖音扫码：页面截图只用于比对，只有本轮首方响应的隔离重绘结果可发布。"""

import asyncio
import base64
import json
from collections.abc import Callable
from typing import LiteralString

from playwright.async_api import Browser, Page, Request

LOGIN = "https://www.douyin.com/"
QR = LOGIN + "passport/web/get_qrcode/"
PREFIX = "data:image/png;base64,"
LIMIT = 512 * 1024
UNSAFE = "无法确认抖音二维码来源或显示状态"


def source(body: bytes) -> str:
    if len(body) > 2 * LIMIT:
        raise OSError(UNSAFE)
    try:
        doc = json.loads(body)
        value = doc["data"]["qrcode"]
        if (
            not isinstance(value, str)
            or doc.get("message") != "success"
            or doc["data"].get("error_code", 0) != 0
        ):
            raise ValueError
        encoded = value.removeprefix(PREFIX)
        png = base64.b64decode(encoded, validate=True)
        if (
            len(png) > LIMIT
            or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or png[16:20] != png[20:24]
            or not 64 <= int.from_bytes(png[16:20], "big") <= 1024
            or b"acTL" in png
        ):
            raise ValueError
        return PREFIX + base64.b64encode(png).decode("ascii")
    except (ValueError, TypeError, KeyError, RecursionError):
        raise OSError(UNSAFE) from None


# 仅在无脚本、无平台登录态的独立页面检查三角定位图案，排除纯色图等异常响应。
# 不解码或记录二维码内容。来源以本会话首方响应为准，不能只凭图案放行。
FINDERS = """img => {
    const n = img.naturalWidth;
    if (!n || n !== img.naturalHeight) return false;
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = n;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = 'white';
    ctx.fillRect(0, 0, n, n);
    ctx.drawImage(img, 0, 0);
    const pixels = ctx.getImageData(0, 0, n, n).data;
    const black = (x,y) => pixels[(y*n+x)*4+1] < 128;
    let left = n, top = n, right = -1, bottom = -1;
    for (let y=0; y<n; y++) for (let x=0; x<n; x++) {
        if (black(x,y)) {
            left = Math.min(left,x); right = Math.max(right,x);
            top = Math.min(top,y); bottom = Math.max(bottom,y);
        }
    }
    const width = right-left+1;
    if (width < 21 || Math.abs(width-(bottom-top+1)) > 1) return false;
    for (let cells=21; cells<=Math.min(177,width); cells+=4) {
        const center = i => Math.floor((i+0.5)*width/cells);
        let ok = true;
        for (let y=0; ok && y<7; y++) for (let x=0; x<7; x++) {
            const dark = Math.max(Math.abs(x-3),Math.abs(y-3)) !== 2;
            if (black(left+center(x),top+center(y)) !== dark ||
                black(right-center(x),top+center(y)) !== dark ||
                black(left+center(x),bottom-center(y)) !== dark) {
                ok = false;
                break;
            }
        }
        if (ok) return true;
    }
    return false;
}"""


class DouyinScan:
    def __init__(self, page: Page, publish: Callable[[bytes | None], None]):
        self.page = page
        self.publish = publish
        self.request: Request | None = None
        self.image: str | None = None
        self.expected: bytes | None = None
        self.shown = False
        self.first_failure: LiteralString | None = None
        self.qr = page.locator("img[aria-label='二维码']")
        self.navigated = False
        page.on("framenavigated", self.navigation)
        page.on("request", self.requested)
        page.context.on("page", lambda *_: self.invalidate("extra_page"))
        page.on("frameattached", lambda *_: self.invalidate("frame_attached"))
        page.on("close", lambda *_: self.invalidate("closed"))

    def clear(self) -> None:
        if self.shown:
            self.publish(None)
            self.shown = False

    @property
    def invalid(self) -> bool:
        return self.first_failure is not None

    def invalidate(self, reason: LiteralString) -> None:
        # 只在本次实例中保留首个固定分类，关页等后续事件不能覆盖。
        if self.first_failure is None:
            self.first_failure = reason
        self.clear()

    def navigation(self, *_: object) -> None:
        if self.navigated:
            self.invalidate("navigation")
        self.navigated = True

    def requested(self, request: Request) -> None:
        if request.url.split("?")[0] != QR:
            return
        self.clear()
        self.image = None
        self.expected = None
        self.request = request
        if (
            request.method != "GET"
            or request.frame != self.page.main_frame
            or request.resource_type not in {"xhr", "fetch"}
            or request.redirected_from
        ):
            self.invalidate("request_origin")

    def check_page(self) -> None:
        if self.page.url != LOGIN:
            self.invalidate("main_url")
        if self.page.context.pages != [self.page]:
            self.invalidate("extra_page")
        if self.invalid:
            raise OSError(UNSAFE)

    async def guard(self) -> None:
        self.check_page()
        challenge = self.page.get_by_text("请完成下列验证").filter(visible=True)
        if await challenge.count():
            self.invalidate("challenge")
            raise OSError("平台要求本人完成安全验证")
        self.check_page()
        if await self.qr.count() > 1:
            self.invalidate("multiple_candidates")
            raise OSError(UNSAFE)

    async def match(self, request: Request, image: str) -> int:
        await self.guard()
        if self.request != request or self.invalid or not await self.qr.is_visible():
            raise OSError(UNSAFE)
        size = await self.qr.evaluate(
            """(img, expected) => {
            const r = img.getBoundingClientRect();
            if (!img.complete || img.currentSrc !== expected || img.naturalWidth === 0 ||
                r.width !== r.height || r.width < 64 || r.width > 1024 ||
                r.x < 0 || r.y < 0 || r.right > innerWidth || r.bottom > innerHeight ||
                document.elementFromPoint(r.x+r.width/2, r.y+r.height/2) !== img) return 0;
            return r.width;
        }""",
            image,
        )
        if type(size) is not int or not 64 <= size <= 1024:
            raise OSError(UNSAFE)
        return size

    async def inspect(self, clean: Page) -> None:
        request = self.request
        if request is None:
            raise OSError(UNSAFE)
        if self.image is None:
            response = await request.response()
            if (
                not response
                or response.status != 200
                or response.url != request.url
                or response.headers.get("content-type", "").split(";")[0].lower()
                != "application/json"
            ):
                self.invalidate("response_metadata")
                raise OSError(UNSAFE)
            try:
                image = source(await response.body())
            except OSError:
                self.invalidate("response_format")
                raise
            size = await self.match(request, image)
            await clean.set_content(
                f'<style>body{{margin:0}}</style><img width="{size}" height="{size}" src="{image}">'
            )
            reference = clean.locator("img")
            if not await reference.evaluate(FINDERS):
                raise OSError(UNSAFE)
            rendered = await reference.screenshot(timeout=2000)
            if self.request != request or len(rendered) > LIMIT:
                raise OSError(UNSAFE)
            self.expected = rendered
            self.image = image
        image = self.image
        expected = self.expected
        if not image or not expected:
            raise OSError(UNSAFE)
        size = await self.match(request, image)
        actual = await self.qr.screenshot(timeout=2000)
        if actual != expected or await self.match(request, image) != size:
            raise OSError(UNSAFE)
        if self.invalid or self.request != request or self.image != image:
            raise OSError(UNSAFE)
        if not self.shown:
            self.publish(expected)
            self.shown = True

    async def run(self, browser: Browser) -> bytes:
        clean = await browser.new_page(
            offline=True, java_script_enabled=False, service_workers="block", accept_downloads=False
        )
        try:
            await self.page.goto(LOGIN, wait_until="domcontentloaded")
            opened = False
            while True:
                await self.guard()
                issued = self.request if self.expected else None
                if await self.qr.is_visible():
                    try:
                        await self.inspect(clean)
                    except OSError:
                        self.invalidate("image_check")
                        raise
                else:
                    self.clear()
                    if not opened and not self.request:
                        login = self.page.get_by_text("登录", exact=True).first
                        if await login.is_visible():
                            opened = True
                            await login.click(timeout=3000)
                if issued and issued == self.request:
                    cookies = await self.page.context.cookies([LOGIN])
                    if any(c["name"] == "sessionid" and c["value"] for c in cookies):
                        state = await self.page.context.storage_state()
                        await self.guard()
                        if self.request != issued or self.invalid:
                            raise OSError(UNSAFE)
                        self.clear()
                        return json.dumps(state, separators=(",", ":")).encode()
                await asyncio.sleep(0.3)
        finally:
            self.clear()
            await clean.close()
