"""抖音扫码：页面截图只用于比对，只有本轮首方响应的隔离重绘结果可发布。"""

import asyncio
import base64
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import LiteralString
from urllib.parse import urlsplit

from playwright.async_api import Browser, Error, Frame, Page, Request, Response

from finintel.auth.douyin_manual import operate
from finintel.auth.egress import allowed, challenge_read
from finintel.auth.gateway import permitted
from finintel.auth.handoff import ManualSession
from finintel.auth.scan_failure import ScanBlocked, ScanFailure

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


def resource_group(host: str, path: str, method: str) -> str:
    """仅输出有限类别。不得以诊断标签作为出口授权条件。"""
    label = (host + path).lower()
    if not any(word in label for word in ("captcha", "verify", "puzzle")):
        return "other"
    origin = {
        "www.douyin.com": "home",
        "verify.zijieapi.com": "verify_zj",
        "verify.snssdk.com": "verify_sdk",
        "lf-security.bytegoofy.com": "security_cdn",
        "lf-cdn-tos.bytescm.com": "static_cdn",
    }.get(host, "other")
    operation = {
        "/captcha/get": "challenge_get",
        "/captcha/verify": "challenge_submit",
        "/captcha/refresh": "challenge_refresh",
    }.get(path, "other")
    if operation == "other":
        if path.endswith(".js"):
            operation = "script"
        elif any(part in path.lower().split("/") for part in ("report", "log", "monitor")):
            operation = "telemetry"
        elif "captcha" in path.lower():
            operation = "captcha"
    verb = {"GET": "get", "POST": "post", "OPTIONS": "options"}.get(method, "other")
    return f"challenge_{origin}_{operation}_{verb}"


class WaitForDetach(Exception):
    """定位控件期间出现临时子框架，先撤回本次定位。"""


class DouyinScan:
    def __init__(
        self,
        page: Page,
        publish: Callable[[bytes | None], None],
        *,
        manual: ManualSession | None = None,
    ):
        self.manual = manual
        self.verifying = False
        self.failures: set[tuple[str, str, str]] = set()
        self.page = page
        self.publish = publish
        self.request: Request | None = None
        self.image: str | None = None
        self.expected: bytes | None = None
        self.shown = False
        self.first_failure: LiteralString | None = None
        self.qr = page.locator("img[aria-label='二维码']")
        self.navigations = 0
        self.child: Frame | None = None
        self.blocked: Request | None = None
        self.failed = False
        self.deadline = 0.0
        self.attachments = 0
        self.transient_candidate = False
        self.locating = False
        self.location_epoch = 0
        self.document: Request | None = None
        self.document_ready = False
        self.pending = False
        page.on("response", self.response)
        page.on("framenavigated", self.navigation)
        page.on("request", self.requested)
        page.context.on("page", lambda *_: self.invalidate("extra_page"))
        page.on("frameattached", self.attach)
        page.on("framedetached", self.detach)
        page.on("requestfailed", self.request_failed)
        page.on("close", lambda *_: self.invalidate("closed"))

    def reject_frame(self, reason: LiteralString) -> None:
        if not self.invalid:
            phase = "root"
            if self.manual and self.manual.active:
                phase = "manual"
            elif self.locating:
                phase = "locating"
            elif self.request:
                phase = "qr"
            logging.getLogger(__name__).warning(
                "douyin_scan_frame reason=%s phase=%s count=%d", reason, phase, self.attachments
            )
        self.invalidate("frame_attached")

    def attach(self, frame: Frame) -> None:
        if self.manual and self.manual.active:
            self.reject_frame("during_input")
        elif self.child or frame.parent_frame != self.page.main_frame:
            self.reject_frame("overlap_or_nested")
        elif self.attachments >= 2:
            self.reject_frame("limit")
        elif self.request or self.pending or not self.document_ready:
            self.reject_frame("document_state")
        else:
            # 只有上一个被拒绝的子文档已经失败、移除，才考虑无请求的第二次挂载。
            self.transient_candidate = (
                self.attachments == 1
                and self.failed
                and self.blocked is not None
                and frame.url in ("", "about:blank")
            )
            self.attachments += 1
            self.child = frame
            self.failed = False
            self.blocked = None
            self.deadline = asyncio.get_running_loop().time() + 2

    def report_failures(self) -> None:
        for kind, group, reason in sorted(self.failures):
            logging.getLogger(__name__).warning(
                "douyin_resource kind=%s group=%s reason=%s", kind, group, reason
            )

    def request_failed(self, request: Request) -> None:
        if request == self.blocked:
            self.failed = True
        if not self.manual or self.request or self.invalid:
            return
        kind = request.resource_type
        if kind not in {"image", "script", "fetch", "xhr"}:
            return
        try:
            target = urlsplit(request.url)
            if target.scheme != "https":
                return
            group = resource_group(target.netloc, target.path, request.method)
            if request.redirected_from:
                reason = "redirect"
            elif request.method != "GET":
                reason = "method"
            elif challenge_read("douyin", request.url):
                reason = "challenge_load"
            elif not allowed("douyin", request.url, assets=True):
                reason = "origin"
            elif not permitted("douyin", request.url):
                reason = "path"
            else:
                reason = "after_policy"
        except ValueError:
            return
        entry = kind, group, reason
        if entry not in self.failures:
            self.failures.add(entry)
            if self.verifying:
                logging.getLogger(__name__).warning(
                    "douyin_resource kind=%s group=%s reason=%s", *entry
                )

    def detach(self, frame: Frame) -> None:
        if frame != self.child:
            self.reject_frame("unexpected_detach")
        elif asyncio.get_running_loop().time() > self.deadline:
            self.reject_frame("late_detach")
        elif not self.failed and not (
            self.transient_candidate
            and self.blocked is None
            and frame.url in ("", "about:blank")
            and self.page.url == LOGIN
            and self.request is None
            and not self.pending
        ):
            self.reject_frame("missing_failure" if self.blocked else "no_document")
        self.transient_candidate = False
        self.child = None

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

    def response(self, response: Response) -> None:
        if self.manual and challenge_read("douyin", response.url) and response.status == 200:
            logging.getLogger(__name__).info("douyin_challenge read=delivered")
        if response.request == self.blocked:
            self.reject_frame("response")
            return
        if response.request != self.document:
            return
        mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if response.status != 200 or response.url != LOGIN or mime != "text/html":
            self.invalidate("document_response")
            return
        self.document_ready = True

    def navigation(self, frame: Frame) -> None:
        if frame != self.page.main_frame:
            if frame != self.child or not (
                frame.url in ("", "about:blank")
                or (
                    self.failed
                    and self.blocked
                    and frame.url in (self.blocked.url, "chrome-error://chromewebdata/")
                )
            ):
                self.reject_frame("navigation")
            return
        if (
            self.child
            or frame.url != LOGIN
            or not self.document_ready
            or self.navigations >= 2
            or self.request is not None
        ):
            self.invalidate("navigation")
        self.navigations += 1
        self.pending = False

    def requested(self, request: Request) -> None:
        if self.transient_candidate and self.child:
            try:
                if request.frame == self.child:
                    self.transient_candidate = False
            except Error:
                self.transient_candidate = False
        if request.resource_type == "document" and request.frame != self.page.main_frame:
            if (
                request.frame != self.child
                or self.blocked
                or request.method != "GET"
                or not request.is_navigation_request()
                or request.redirected_from
                or not request.url.startswith("https://")
                or request.url.startswith(LOGIN)
                or permitted("douyin", request.url)
            ):
                self.reject_frame("document_policy")
            else:
                self.blocked = request
            return
        if self.child and (request.resource_type == "document" or request.url.split("?")[0] == QR):
            self.reject_frame("overlap_request")
            return
        if request.resource_type == "document":
            if (
                request.url != LOGIN
                or request.method != "GET"
                or request.redirected_from
                or not request.is_navigation_request()
                or request.frame != self.page.main_frame
                or self.pending
                or self.navigations >= 2
                or self.request is not None
            ):
                self.invalidate("document_request")
                return
            self.document = request
            self.pending = True
            self.document_ready = False
            return
        if request.url.split("?")[0] != QR:
            return
        self.clear()
        self.image = None
        self.expected = None
        self.request = request
        if (
            self.pending
            or not self.navigations
            or request.method != "GET"
            or request.frame != self.page.main_frame
            or request.resource_type not in {"xhr", "fetch"}
            or request.redirected_from
        ):
            self.invalidate("request_origin")

    def check_page(self) -> None:
        if self.child and asyncio.get_running_loop().time() >= self.deadline:
            self.reject_frame("timeout")
        if self.page.url != LOGIN:
            self.invalidate("main_url")
        if self.page.context.pages != [self.page]:
            self.invalidate("extra_page")
        if self.invalid:
            raise OSError(UNSAFE)

    def check_manual(self) -> None:
        self.check_page()
        if (
            self.manual
            and not self.manual.active
            and (self.child or self.attachments != self.location_epoch)
        ):
            raise WaitForDetach
        if (
            not self.document_ready
            or self.pending
            or self.child
            or self.request
            or self.page.frames != [self.page.main_frame]
        ):
            raise OSError("验证页面已变更")

    async def guard(self) -> None:
        self.check_page()
        challenge = self.page.get_by_text(
            re.compile(r"请完成下列验证|^安全验证$|请拖动滑块|滑动滑块完成验证")
        ).filter(visible=True)
        while await challenge.count():
            self.clear()
            if not self.manual or self.request is not None:
                self.invalidate("challenge")
                raise OSError("平台要求本人完成安全验证")
            if not self.verifying:
                self.verifying = True
                self.report_failures()
            if self.child or self.pending:
                self.check_page()
                await asyncio.sleep(0.1)
                continue
            try:
                self.locating = True
                self.location_epoch = self.attachments
                await operate(self.page, challenge, self.manual, self.check_manual)
            except WaitForDetach:
                continue
            except (Error, OSError):
                self.check_page()
                if not self.manual.active and self.attachments != self.location_epoch:
                    continue
                self.invalidate("challenge")
                raise
            finally:
                self.locating = False
            # 释放输入后由官方页面更新。仍显示验证时重新核验并换代。
            await asyncio.sleep(0.6)
            self.check_page()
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

    async def run(
        self, browser: Browser, *, offer: Callable[[], Awaitable[None]] | None = None
    ) -> bytes:
        clean = await browser.new_page(
            offline=True, java_script_enabled=False, service_workers="block", accept_downloads=False
        )
        try:
            await self.page.goto(LOGIN, wait_until="domcontentloaded")
            if offer:
                await self.guard()
                await offer()
            opened = False
            while True:
                await self.guard()
                if self.pending or self.child:
                    await asyncio.sleep(0.1)
                    continue
                issued = self.request if self.expected else None
                if await self.qr.is_visible():
                    try:
                        await self.inspect(clean)
                    except OSError:
                        self.invalidate("image_check")
                        raise
                else:
                    self.clear()
                    if not opened and not self.request and not self.pending:
                        login = self.page.get_by_text("登录", exact=True).first
                        if await login.is_visible():
                            await self.guard()
                            if self.child or self.pending or self.request:
                                continue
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
        except (Error, OSError):
            if self.first_failure == "challenge":
                raise ScanBlocked(ScanFailure.CHALLENGE) from None
            if self.first_failure == "frame_attached":
                raise ScanBlocked(ScanFailure.FRAME) from None
            if self.first_failure in {
                "request_origin",
                "multiple_candidates",
                "response_metadata",
                "response_format",
                "image_check",
            }:
                raise ScanBlocked(ScanFailure.QR_REJECTED) from None
            raise
        finally:
            self.clear()
            await clean.close()
