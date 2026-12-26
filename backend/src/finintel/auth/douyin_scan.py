"""抖音扫码：等待官网二维码图片可见，仅发布本轮首方图片，不截取页面浮层。"""

import asyncio
import base64
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import LiteralString
from urllib.parse import urlsplit

from playwright.async_api import Browser, Error, Frame, Locator, Page, Request, Response

from finintel.auth.challenge_images import image_candidate
from finintel.auth.douyin_manual import operate, verification_document
from finintel.auth.egress import allowed, challenge_read, challenge_submit
from finintel.auth.gateway import permitted
from finintel.auth.handoff import ManualSession, digest
from finintel.auth.navigation_probe import NavigationProbe, passport_script_shape
from finintel.auth.scan_failure import ScanBlocked, ScanFailure
from finintel.auth.verification_followup import (
    FORM,
    HOME_SCRIPT,
    PASSPORT_SCRIPT,
    followup,
    verification_result,
)
from finintel.auth.verification_trace import Moment, VerificationTrace
from finintel.heartbeat import count_activity

LOGIN = "https://www.douyin.com/"
QR = LOGIN + "passport/web/get_qrcode/"
PREFIX = "data:image/png;base64,"
LIMIT = 512 * 1024
UNSAFE = "无法确认抖音二维码来源或显示状态"
CHALLENGE_TITLE = re.compile(r"请完成下列验证|^安全验证$|请拖动滑块|滑动滑块完成验证")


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


def resource_detail(host: str, path: str) -> str:
    """仅输出预设标签。查询参数、动态路径和未知主机均不进入日志。"""
    family = next(
        (
            d.replace(".", "_")
            for d in (
                "verify.zijieapi.com",
                "verify.snssdk.com",
                "douyin.com",
                "bytedance.com",
                "byteoversea.com",
                "bytegoofy.com",
                "bytescm.com",
                "bytetos.com",
                "byted.org",
                "douyinstatic.com",
                "byteimg.com",
                "toutiao.com",
                "volccdn.com",
                "bytednsdoc.com",
                "zijieapi.com",
                "snssdk.com",
                "pstatp.com",
                "byted-static.com",
                "yhgfb-cn-static.com",
                "iesdouyin.com",
                "ibytedapm.com",
                "applogcdn.com",
            )
            if host == d or host.endswith("." + d)
        ),
        "unknown",
    )
    hints = (
        "verifycenter",
        "verify",
        "captcha",
        "feedback",
        "log",
        "report",
        "monitor",
        "event",
        "collect",
        "check",
        "token",
        "ticket",
        "config",
        "init",
        "result",
        "validate",
        "auth",
        "sdk",
        "web",
        "security",
        "static",
        "passport",
        "risk",
        "index",
        "bundle",
        "main",
        "plugin",
        "slardar",
        "tea",
        "track",
        "analytics",
        "data",
        "error",
        "v1",
        "v2",
        "v3",
    )
    parts = set(re.split(r"[^a-z0-9]+", path.lower()))
    return family + "_" + ("_".join(k for k in hints if k in parts) or "other")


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


class WaitingForQr(Exception):
    """松手后首方出码请求已到，禁止继续交接旧验证区域。"""


class InvalidObservation(OSError):
    """页面观察失效；原因只能是程序内固定的短分类。"""

    def __init__(self, reason: str):
        if not re.fullmatch(r"[a-z_]{1,32}", reason):
            reason = "unknown"
        self.reason = reason
        super().__init__(UNSAFE)


class WaitForDetach(Exception):
    """定位控件期间出现临时子框架，先撤回本次定位。"""


class ImagePending(OSError):
    """仅在本轮首张图出现时允许短暂等待。原因只能是本地固定分类。"""

    def __init__(self, reason: LiteralString):
        super().__init__(UNSAFE)
        self.reason = reason


QR_SOURCE = r"""(img, expected) => {
    if (!img.complete || !img.naturalWidth) return 'decode';
    // 浏览器按文件内容识别 PNG。仅归一化 data URI 包装，载荷仍须完全相同。
    const src = img.currentSrc;
    if (src !== expected) {
        const prefix = /^data:image\/(?:png|jpe?g);base64,/i.exec(src);
        if (!prefix || src.length > expected.length + 8192 ||
            src.slice(prefix[0].length).replace(/[\t\n\r ]/g, '') !==
            expected.slice(expected.indexOf(',') + 1)) return 'source';
    }
    return 'ready';
}"""


async def reference_png(clean: Page, image: str) -> bytes:
    # 发布图只来自本次官方响应，页面图层不会进入输出。
    await clean.set_content(
        f'<!doctype html><style>body{{margin:0}}img{{display:block}}</style><img src="{image}">'
    )
    reference = clean.locator("img")
    if not await reference.evaluate(FINDERS):
        raise ImagePending("image_finders")
    output = await reference.screenshot(timeout=2000)
    if len(output) > LIMIT:
        raise ImagePending("image_size")
    return output


class DouyinScan:
    def __init__(
        self,
        page: Page,
        publish: Callable[[bytes | None], None],
        *,
        manual: ManualSession | None = None,
        native: bool = False,
        read_url: str | None = None,
    ):
        self.read_url = read_url
        self.native = native
        self.manual = manual
        self.trace = VerificationTrace()
        self.probe = NavigationProbe(manual.diagnostic) if manual else None
        self.verifying = False
        self.failures: set[tuple[str, str, str]] = set()
        self.page = page
        self.publish = publish
        self.request: Request | None = None
        self.image: str | None = None
        self.expected: bytes | None = None
        self.shown = False
        self.qr_published = False
        self.first_failure: LiteralString | None = None
        self.qr = page.locator(
            "img[aria-label='二维码'],img[alt='二维码'],img[aria-label='扫码登录']"
        )
        self.challenge_epoch = 0
        self.navigations = 0
        self.login_count = -1
        self.script_errors = 0
        self.failed_assets: list[bytes] = []
        self.diagnostics_left = 20
        self.submits_finished = 0
        self.resume_until = 0.0
        self.restored = False
        self.restoring = False
        self.child: Frame | None = None
        self.blocked: Request | None = None
        self.failed = False
        self.deadline = 0.0
        self.attachments = 0
        self.transient_candidate = False
        self.locating = False
        self.location_epoch = 0
        self.document: Request | None = None
        self.verification_frames: dict[Frame, Request] = {}
        self.document_ready = False
        self.pending = False
        page.on("response", self.response)
        if manual:
            page.on("requestfinished", self.finished)
            page.on("pageerror", self.script_error)
        page.on("framenavigated", self.navigation)
        page.on("request", self.requested)
        page.on("popup", lambda *_: self.invalidate("extra_page"))
        if native:
            page.on("response", self.observe_submission)
            page.on("framedetached", self.forget_verification)
        else:
            page.on("frameattached", self.attach)
            page.on("framedetached", self.detach)
        page.on("requestfailed", self.request_failed)
        page.on("close", lambda *_: self.invalidate("closed"))

    def flow(self, step: LiteralString) -> None:
        if self.manual:
            logging.getLogger("finintel.auth.flow").warning(
                "dy_flow run=%s step=%s nav=%d pending=%d login=%d errors=%d",
                self.manual.diagnostic,
                step,
                self.navigations,
                self.pending,
                self.login_count,
                self.script_errors,
            )

    def script_error(self, error: Error) -> None:
        self.script_errors += 1
        if self.script_errors > 10:
            return
        if self.probe:
            self.probe.fault(error)
        message = str(error).lower()
        if "script error" in message:
            self.flow("script_cross_origin")
        elif "not defined" in message:
            self.flow("script_reference")
        elif "syntax" in message or "unexpected token" in message:
            self.flow("script_syntax")
        elif "chunk" in message or "dynamically imported" in message:
            self.flow("script_chunk")
        elif "fetch" in message or "network" in message or "xmlhttprequest" in message:
            self.flow("script_network")
        elif "undefined" in message or "null" in message:
            self.flow("script_missing")
        elif "security" in message or "denied" in message:
            self.flow("script_security")
        else:
            self.flow("script_other")

    def finished(self, request: Request) -> None:
        if request == self.document:
            self.flow("home_body_finished")
            return
        extra = followup("douyin", request.url)
        if extra:
            if extra == HOME_SCRIPT:
                if self.probe:
                    self.probe.entry_finished(request.url)
                self.flow("entry_browser_finished")
                return
            if extra == PASSPORT_SCRIPT:
                self.flow("passport_browser_finished")
                return
            self.flow("form_browser_finished" if extra == FORM else "script_browser_finished")
            return
        if challenge_submit("douyin", request.url) and request.method == "POST":
            if self.manual and self.manual.confirmed_submission is request:
                self.manual.confirmed_submission = None
                if self.verifying and not self.restored:
                    self.resume_until = asyncio.get_running_loop().time() + 10
                    self.flow("verified_response")
            self.submits_finished += 1
            self.flow("chromium_finished")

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
        if request == self.document and self.pending:
            self.pending = False
            self.restoring = False
            self.invalidate("home_document_failed")
            return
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
            if self.native:
                reason = "network"
            elif request.redirected_from:
                reason = "redirect"
            elif request.method == "POST" and challenge_submit("douyin", request.url):
                reason = "submit_failed"
            elif followup("douyin", request.url):
                reason = "followup_failed"
            elif request.method != "GET":
                reason = "method"
            elif kind == "image" and image_candidate("douyin", request.url):
                reason = "image_load"
            elif challenge_read("douyin", request.url):
                reason = "challenge_load"
            elif not allowed("douyin", request.url):
                reason = "origin"
            elif not permitted("douyin", request.url):
                reason = "path"
            else:
                reason = "after_policy"
        except ValueError:
            return
        if self.diagnostics_left and (
            group in {"challenge_verify_zj_other_post", "challenge_other_script_get"}
            or (self.submits_finished and kind in {"script", "xhr", "fetch"})
        ):
            self.diagnostics_left -= 1
            asset = digest(target.netloc + target.path)
            if asset not in self.failed_assets:
                self.failed_assets.append(asset)
            logging.getLogger("finintel.auth.flow").warning(
                "dy_flow run=%s step=%s after=%d asset=%d kind=%s "
                "group=%s reason=%s detail=%s shape=%s",
                self.manual.diagnostic,
                "request_failed" if self.native else "blocked",
                self.submits_finished,
                self.failed_assets.index(asset),
                kind,
                group,
                reason,
                resource_detail(target.netloc, target.path),
                (passport_script_shape(target.path, target.query) or "other")
                if kind == "script"
                else "other",
            )
        entry = kind, group, reason
        if entry not in self.failures:
            self.failures.add(entry)
            if kind == "script" and reason == "origin":
                self.flow(
                    "static_script"
                    if target.netloc.endswith(
                        (".douyinstatic.com", ".bytescm.com", ".bytegoofy.com")
                    )
                    else "other_script"
                )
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
            self.flow(reason)
        self.clear()

    def home(self, url: str) -> bool:
        # Chromium 序列化的 HTTPS 来源须含主机后的斜线。仅接受站方自行切换的路径。
        if self.read_url and not self.read_url.startswith(LOGIN):
            return url == self.read_url
        return url.startswith(LOGIN) if self.native else url == LOGIN

    def forget_verification(self, frame: Frame) -> None:
        self.verification_frames.pop(frame, None)

    def current_verification(self, frame: Frame, document: Request) -> bool:
        return (
            self.verification_frames.get(frame) is document
            and not frame.is_detached()
            and frame.parent_frame == self.page.main_frame
            and frame.url.partition("#")[0] == document.url.partition("#")[0]
            and verification_document(frame.url)
        )

    def trusted_source(self, frame: Frame) -> bool:
        if frame == self.page.main_frame:
            return True
        document = self.verification_frames.get(frame)
        return document is not None and self.current_verification(frame, document)

    async def snapshot(self, stage: Moment) -> None:
        if not self.read_url and self.native and self.trace.start and not self.qr_published:
            await self.trace.moment(self.page, LOGIN, stage, self.trusted_source)

    def verification_failure(self, exc: Error | OSError) -> None:
        # 只记录固定分类，禁止记录浏览器异常原文、页面地址或操作坐标。
        if self.request is not None:
            self.flow("verification_request_overlap")
        elif isinstance(exc, Error):
            message = exc.message.lower()
            if "detached" in message or "not attached" in message:
                self.flow("verification_detached")
            elif "execution context" in message or "navigation" in message:
                self.flow("verification_navigating")
            elif "timeout" in message:
                self.flow("verification_timeout")
            elif "screenshot" in message:
                self.flow("verification_screenshot")
            else:
                self.flow("verification_browser_error")
        elif self.manual and self.manual.checking:
            self.flow("verification_control_changed")
        else:
            self.flow("verification_not_ready")

    async def observe_submission(self, response: Response) -> None:
        """只观察官方页面已提交的结果，既不重发也不据此判定登录。"""
        if (
            not self.manual
            or response.status != 200
            or not challenge_submit("douyin", response.url)
            or response.request.method != "POST"
            or not self.trusted_source(response.request.frame)
        ):
            return
        try:
            async with asyncio.timeout(2):
                result = verification_result(await response.body())
        except (Error, TimeoutError):
            result = "unavailable"
        logging.getLogger("finintel.auth.flow").warning(
            "dy_flow run=%s step=http_200 result=%s", self.manual.diagnostic, result
        )

    def response(self, response: Response) -> None:
        if (
            self.native
            and response.request.resource_type == "document"
            and verification_document(response.url)
            and response.frame.parent_frame == self.page.main_frame
            and response.request.is_navigation_request()
            and response.request.method == "GET"
            and not response.request.redirected_from
            and not response.from_service_worker
            and response.status == 200
            and response.headers.get("content-type", "").split(";")[0].strip().lower()
            == "text/html"
        ):
            self.verification_frames[response.frame] = response.request
            self.flow("verification_frame_received")
            return
        if self.manual and challenge_read("douyin", response.url) and response.status == 200:
            logging.getLogger(__name__).info("douyin_challenge read=delivered")
        if response.request == self.blocked:
            self.reject_frame("response")
            return
        if response.request != self.document:
            return
        if self.native and response.status in {301, 302, 303, 307, 308}:
            return
        mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if self.read_url and response.url == self.read_url and mime == "application/json":
            self.document_ready = True
            return
        if response.status != 200 or not self.home(response.url) or mime != "text/html":
            self.invalidate("document_response")
            return
        self.document_ready = True
        self.flow("html_received")

    def navigation(self, frame: Frame) -> None:
        if frame != self.page.main_frame:
            if self.native:
                return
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
            or not self.home(frame.url)
            or not self.document_ready
            or (not self.native and self.navigations >= 2 and not self.restoring)
            or (not self.native and self.request is not None)
        ):
            self.invalidate("navigation")
        if self.restoring and self.pending and not self.invalid:
            # 新文档不能继承原文档的挂载计数，也不能继承其被拒绝的子页。
            self.attachments = 0
            self.location_epoch = 0
            self.transient_candidate = False
            self.failed = False
            self.blocked = None
            self.deadline = 0.0
            self.flow("fresh_document")
        self.restoring = False
        self.resume_until = 0.0
        self.navigations += 1
        self.pending = False
        self.flow("main_committed")

    def requested(self, request: Request) -> None:
        if self.native and request.resource_type == "document":
            if request.frame != self.page.main_frame:
                self.forget_verification(request.frame)
                return
            self.verification_frames.clear()
            if not request.is_navigation_request() or not self.home(request.url):
                self.invalidate("document_request")
                return
            # 浏览器自行处理导航和重定向。进入新文档时旧码立即撤回，
            # 保留本次曾展示合法二维码的事实，以便手机确认后页面自行重载。
            self.clear()
            self.request = None
            self.expected = None
            self.image = None
            self.document = request
            self.pending = True
            self.document_ready = False
            self.challenge_epoch += 1
            self.flow("home_request")
            return
        if (
            self.native
            and self.manual
            and request.method == "POST"
            and challenge_submit("douyin", request.url)
            and self.trusted_source(request.frame)
        ):
            self.manual.consume_submission()
        if challenge_submit("douyin", request.url) or challenge_read("douyin", request.url):
            self.resume_until = 0.0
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
            # 只观察官网自然发起的主文档请求，绝不主动重载验证现场。
            resume = bool(
                self.resume_until
                and asyncio.get_running_loop().time() < self.resume_until
                and self.manual
                and not self.manual.active
                and not self.manual.checking
                and not self.restored
                and self.document_ready
                and not self.child
                and self.page.url == LOGIN
                and not self.invalid
            )
            if (
                request.url != LOGIN
                or request.method != "GET"
                or request.redirected_from
                or not request.is_navigation_request()
                or request.frame != self.page.main_frame
                or self.pending
                or (self.navigations >= 2 and not resume)
                or self.request is not None
            ):
                self.invalidate("document_request")
                return
            if resume:
                self.restoring = self.restored = True
                self.resume_until = 0.0
                self.flow("native_resume")
            self.flow("home_request")
            self.document = request
            self.pending = True
            self.document_ready = False
            return
        if self.read_url or request.url.split("?")[0] != QR:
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
        elif self.manual:
            logging.getLogger(__name__).warning("douyin_qr stage=requested")

    def check_page(self) -> None:
        if self.native and self.manual:
            self.manual.lease.check()
        if self.child and asyncio.get_running_loop().time() >= self.deadline:
            self.reject_frame("timeout")
        if not self.home(self.page.url):
            self.invalidate("main_url")
        if self.page.context.pages != [self.page]:
            self.invalidate("extra_page")
        if self.invalid:
            raise InvalidObservation(self.first_failure or "unknown")

    def check_manual(self) -> None:
        self.check_page()
        if (
            self.manual
            and not self.manual.active
            and (self.child or self.attachments != self.location_epoch)
        ):
            raise WaitForDetach
        if (
            not self.native
            and self.request
            and self.manual
            and self.manual.checking
            and not self.manual.active
        ):
            raise WaitingForQr
        if (
            not self.document_ready
            or self.pending
            or self.child
            or (self.request and not self.native)
            or (not self.native and self.page.frames != [self.page.main_frame])
        ):
            raise OSError("验证页面已变更")

    async def challenge_target(self) -> tuple[Frame, Locator] | None:
        try:
            return await self.read_challenge()
        except Error:
            if not self.native or not self.manual or self.manual.active or not self.manual.checking:
                raise
            # 退出时子文档的销毁通知可能晚于控件失效。只重查一次，不把读取异常当作退出。
            self.check_page()
            await asyncio.sleep(0.08)
            self.check_page()
            return await self.read_challenge()

    async def read_challenge(self) -> tuple[Frame, Locator] | None:
        candidates: list[tuple[Frame, Locator]] = []
        root = self.page.main_frame
        heading = root.get_by_text(CHALLENGE_TITLE).filter(visible=True)
        if await heading.count():
            candidates.append((root, heading))
        for frame, document in tuple(self.verification_frames.items()):
            if not self.current_verification(frame, document):
                continue
            title = frame.get_by_text(CHALLENGE_TITLE).filter(visible=True)
            widget = frame.locator(
                "canvas,[role=slider],img[id*=captcha],img[class*=captcha]"
            ).first
            try:
                challenge = title if await title.count() else widget
                if not await challenge.count():
                    continue
                owner = await frame.frame_element()
                try:
                    if await owner.is_visible() and self.current_verification(frame, document):
                        candidates.append((frame, challenge))
                finally:
                    await owner.dispose()
            except Error:
                if self.current_verification(frame, document):
                    raise
        if len(candidates) > 1:
            self.flow("multiple_verifications")
            self.invalidate("challenge")
            raise OSError("无法确认唯一的验证页面")
        return candidates[0] if candidates else None

    async def guard(self) -> None:
        self.check_page()
        if self.native and self.pending:
            return
        while target := await self.challenge_target():
            frame, challenge = target
            self.clear()
            if (
                not self.native
                and self.request
                and self.manual
                and self.manual.checking
                and not self.manual.active
            ):
                # 只等待原验证层自行退场，不点击、不关闭，不把请求视为验证通过。
                end = asyncio.get_running_loop().time() + 3
                while await self.challenge_target() and asyncio.get_running_loop().time() < end:
                    self.check_page()
                    await asyncio.sleep(0.05)
                if not await self.challenge_target():
                    break
            if not self.manual or (self.request is not None and not self.native):
                self.flow("challenge_during_qr")
                self.invalidate("challenge")
                raise OSError("平台要求本人完成安全验证")
            if not self.verifying:
                self.verifying = True
                self.report_failures()
                if self.probe:
                    await self.probe.snapshot(self.page)
            if self.child or self.pending:
                self.check_page()
                await asyncio.sleep(0.1)
                continue
            self.challenge_epoch += 1
            document = self.document
            child = frame if frame != self.page.main_frame else None
            child_document = self.verification_frames.get(frame)
            try:
                self.locating = True
                self.location_epoch = self.attachments
                if child:
                    self.flow("verification_frame_handoff")
                await self.snapshot("opened")
                await operate(
                    self.page,
                    challenge,
                    self.manual,
                    self.manual_check_for(child, child_document),
                    frame=child,
                    after_release=lambda: self.snapshot("released"),
                )
            except (WaitForDetach, WaitingForQr):
                continue
            except (Error, OSError) as exc:
                self.check_page()
                if not self.manual.active and (
                    self.attachments != self.location_epoch
                    or (self.native and self.document is not document)
                    or (child_document and not self.current_verification(frame, child_document))
                ):
                    continue
                self.verification_failure(exc)
                self.invalidate("challenge")
                raise
            finally:
                self.locating = False
        self.check_page()
        if self.manual and self.manual.checking:
            # 验证层已自行退出。诊断 I/O 不应继续占用交接状态，阻塞官方页面导航。
            self.manual.checking = False
            logging.getLogger(__name__).warning("douyin_qr stage=challenge_closed")
            self.flow("challenge_closed")
            if self.probe:
                await self.probe.snapshot(self.page)
            if self.native:
                await self.snapshot("closed")
            else:
                await self.trace.arm()
        if self.read_url is None and await self.qr.count() > 1:
            self.invalidate("multiple_candidates")
            raise OSError(UNSAFE)

    def manual_check_for(self, child: Frame | None, document: Request | None) -> Callable[[], None]:
        if not child:
            return self.check_manual

        def check() -> None:
            self.check_manual()
            if not document or not self.current_verification(child, document):
                raise WaitForDetach

        return check

    async def match(self, request: Request, image: str) -> None:
        await self.guard()
        if self.request is not request or self.invalid or self.pending:
            raise OSError(UNSAFE)
        if not await self.qr.is_visible():
            raise ImagePending("image_hidden")
        state = await self.qr.evaluate(QR_SOURCE, image, timeout=1500)
        if state != "ready":
            raise ImagePending("image_decode" if state == "decode" else "image_source")

    async def inspect(self, clean: Page) -> None:
        request = self.request
        if request is None:
            self.flow("image_without_request")
            raise OSError(UNSAFE)
        image = self.image
        if image is None:
            response = await request.response()
            if self.native and self.request is not request:
                return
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
        # 同一响应只读一次。等官网图片解码，出图后只跟踪原图及会话是否有效。
        deadline = asyncio.get_running_loop().time() + 1.6
        expected = self.expected
        while True:
            try:
                await self.match(request, image)
                if not expected:
                    expected = await reference_png(clean, image)
                    await self.match(request, image)
                break
            except ImagePending as exc:
                if self.request is not request or self.invalid:
                    raise
                if (
                    self.shown
                    or exc.reason in {"image_finders", "image_size"}
                    or asyncio.get_running_loop().time() >= deadline
                ):
                    self.clear()
                    self.flow(exc.reason)
                    raise
                await asyncio.sleep(0.1)
        if self.invalid or self.pending or self.request is not request:
            raise OSError(UNSAFE)
        self.image, self.expected = image, expected
        if not self.shown:
            self.publish(expected)
            self.qr_published = True
            if self.manual:
                logging.getLogger(__name__).warning("douyin_qr stage=published")
            self.shown = True

    async def confirmed_state(self, issued: Request | None) -> bytes | None:
        document = self.document
        cookies = await self.page.context.cookies([LOGIN])
        if not any(c["name"] == "sessionid" and c["value"] for c in cookies):
            return None
        state = await self.page.context.storage_state()
        await self.guard()
        if self.native and (
            self.pending or not self.document_ready or document is not self.document
        ):
            return None
        if self.request != issued or self.invalid:
            raise OSError(UNSAFE)
        self.clear()
        return json.dumps(state, separators=(",", ":")).encode()

    async def home_wait_stage(self, opened: bool) -> str:
        if self.pending:
            return "document"
        if self.request:
            return "image"
        if opened:
            return "request"
        if self.login_count > 1:
            return "multiple_login"
        if self.child:
            return "child"
        # 只读可见的站点导航标志，不采集页面文本或账号信息。
        try:
            landmarks = self.page.get_by_text(
                re.compile(r"^(精选|推荐|关注|朋友|直播|我的|短剧|放映厅)$")
            ).filter(visible=True)
            if await landmarks.count() >= 2:
                return "home_without_login"
            if await self.page.locator(
                '[aria-busy="true"]:visible, [role="progressbar"]:visible, '
                '[class*="loading" i]:visible, [class*="spinner" i]:visible'
            ).count():
                return "loading"
        except Error:
            return "page_changed"
        return "no_home_signals"

    async def run(
        self, browser: Browser, *, offer: Callable[[], Awaitable[None]] | None = None
    ) -> bytes:
        clean = await browser.new_page(
            offline=True, java_script_enabled=False, service_workers="block", accept_downloads=False
        )
        try:
            count_activity("browser.pages")
            count_activity("browser.contexts")
            if self.native and self.manual:
                await self.trace.arm()
            if self.probe:
                await self.probe.start(self.page)
            await self.page.goto(LOGIN, wait_until="commit" if self.native else "domcontentloaded")
            if offer:
                await self.guard()
                await offer()
            opened = False
            epoch = -1
            deadline = 0.0
            loop = asyncio.get_running_loop()
            while True:
                await self.guard()
                if self.native and self.qr_published and not self.pending:
                    # 手机确认可能先让页面自行重载，旧码已经撤图，不要求新文档再次出码。
                    state = await self.confirmed_state(self.request)
                    if state is not None:
                        return state
                if epoch != self.challenge_epoch:
                    epoch = self.challenge_epoch
                    deadline = loop.time() + 20
                    opened = False
                if not self.expected and loop.time() >= deadline:
                    stage = await self.home_wait_stage(opened)
                    logging.getLogger(__name__).warning("douyin_qr waiting=%s", stage)
                    if self.probe:
                        await self.probe.snapshot(self.page)
                    self.invalidate("qr_timeout")
                    raise OSError(UNSAFE)
                if self.pending or self.child:
                    await asyncio.sleep(0.1)
                    continue
                if self.trace.start and not self.shown:
                    if self.native:
                        if self.request:
                            await self.snapshot("requested")
                    else:
                        await self.trace.capture(self.page, LOGIN, final=bool(self.request))
                    self.check_page()
                issued = self.request
                ready = self.expected is not None
                if await self.qr.is_visible():
                    try:
                        await self.inspect(clean)
                    except (Error, OSError) as exc:
                        if self.native and not self.invalid and issued is not self.request:
                            continue
                        if isinstance(exc, OSError):
                            self.invalidate("image_check")
                        raise
                else:
                    self.clear()
                    if not opened and not self.request and not self.pending:
                        login = self.page.get_by_text("登录", exact=True).filter(visible=True)
                        count = await login.count()
                        if count != self.login_count:
                            self.login_count = count
                            self.flow("login_count")
                        if count == 1:
                            await self.guard()
                            if (
                                self.child
                                or self.pending
                                or self.request
                                or epoch != self.challenge_epoch
                            ):
                                continue
                            await self.snapshot("home")
                            opened = True
                            self.flow("login_click")
                            await login.click(timeout=3000)
                if not self.native and ready and issued and issued == self.request:
                    state = await self.confirmed_state(issued)
                    if state is not None:
                        return state
                await asyncio.sleep(0.3)
        except (Error, OSError):
            if self.native and self.manual and self.first_failure == "challenge":
                # 仅失败时取图的开关不参与手势或页面过渡，避免改变当时的时序。
                await self.trace.arm(failure_only=True)
            await self.snapshot("stopped")
            if self.trace.start and "stopped" not in self.trace.taken and not self.qr_published:
                await asyncio.sleep(0.1)
                await self.snapshot("stopped")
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
                "qr_timeout",
            }:
                raise ScanBlocked(ScanFailure.QR_REJECTED) from None
            raise
        finally:
            self.clear()
            await clean.close()
