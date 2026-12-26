"""Collector 页面适配器。抖音正式授权使用专属浏览器会话。"""

import asyncio
import base64
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic
from typing import Literal

from playwright.async_api import (
    APIRequest,
    APIRequestContext,
    Browser,
    BrowserContext,
    Error,
    ProxySettings,
    Response,
    Route,
    StorageState,
)
from playwright.async_api import Request as BrowserRequest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from finintel.app_runtime import RuntimeContext
from finintel.auth.avatars import Avatars
from finintel.auth.challenge_images import image_candidate
from finintel.auth.channel import CollectorAuth
from finintel.auth.douyin_direct import DirectFallback, DouyinDirect
from finintel.auth.douyin_scan import DouyinScan
from finintel.auth.douyin_session import DouyinSession
from finintel.auth.egress import (
    HOSTS,
    Pin,
    Resolver,
    challenge_read,
    challenge_submit,
    pin,
    resource_url,
)
from finintel.auth.egress import allowed as allowed
from finintel.auth.gateway import DIRECT_STATUS_HEADER, Request, exchange, permitted
from finintel.auth.handoff import ManualSession, Rejected
from finintel.auth.live_endpoints import (
    BILI_IDENTITY_ENDPOINT,
    BILI_LIVE,
    BILI_STATUS_ENDPOINTS,
    REFERER,
    REFLOW_ENDPOINT,
    ROOM_ENDPOINT,
    STATUS_ENDPOINT,
)
from finintel.auth.nickname import VerifiedNickname, mask_nickname
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionBlocked, Unauthorized, Verdict
from finintel.auth.poll_errors import (
    Limited,
    PollTemporary,
    VerificationStopped,
    temporary_http_error,
)
from finintel.auth.read_cleanup import ReadCleanup
from finintel.auth.read_timeouts import BILIBILI_PLAY_TIMEOUT, BILIBILI_READ_TIMEOUT
from finintel.auth.scan_network import browser_proxy
from finintel.auth.scan_sessions import ScanOutput, ScanSessions
from finintel.auth.verification_followup import (
    CREDENTIAL_HEADERS,
    CSRF_HEADER,
    FORM,
    HOME_SCRIPT,
    PAGE_SCRIPTS,
    PASSPORT_SCRIPT,
    followup,
    verification_result,
)
from finintel.collection.accounts import AccountStore, ProfileIdentity
from finintel.collection.binding import public_profile
from finintel.collection.rooms import decimal_id
from finintel.collection.rooms import douyin_reflow as parse_douyin_reflow
from finintel.collection.rooms import douyin_status as parse_douyin_status
from finintel.heartbeat import count_activity

BILI = "https://api.bilibili.com"
DY = "https://www.douyin.com"
LOGIN = {"bilibili": "https://passport.bilibili.com/login", "douyin": DY + "/"}
COOKIE = {"bilibili": "SESSDATA", "douyin": "sessionid"}
_BILI_ORIGINAL_QN = 10000

type Document = dict[str, object]
type _BiliRead = Literal["identity", "room", "play_info", "play_backup"]


def obj(value: object) -> Document:
    return value if isinstance(value, dict) else {}


def _validated_storage(
    platform: Platform, state: bytes, *, cookies_only: bool = False
) -> StorageState:
    """页面和纯请求路径先核验相同的授权边界，再选择需要恢复的状态。"""
    saved: StorageState = json.loads(state)
    if not isinstance(saved, dict) or not isinstance(saved.get("cookies"), list):
        raise ValueError
    if not any(c["name"] == COOKIE[platform] and c["value"] for c in saved["cookies"]):
        raise ValueError
    for cookie in saved["cookies"]:
        domain = cookie["domain"].lstrip(".")
        if domain != platform + ".com" and domain not in HOSTS[platform]:
            raise ValueError
    for origin in saved["origins"]:
        if not allowed(platform, origin["origin"]):
            raise ValueError
    if cookies_only and platform == "bilibili":
        # 纯 JSON 读取不依赖 localStorage。恢复 origins 会逐个打开隐式页面。
        return {"cookies": saved["cookies"], "origins": []}
    return saved


async def _bili_step[T](
    kind: _BiliRead | None,
    stage: Literal["context", "page", "response", "body", "close"],
    operation: Awaitable[T],
) -> T:
    """只记录固定入口、阶段及耗时。并行探测提前结束时，取消不算超时。"""
    if kind is None:
        return await operation
    started = monotonic()
    outcome = "ok"
    try:
        return await operation
    except (PlaywrightTimeoutError, TimeoutError):
        outcome = "timeout"
        raise
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except (Error, OSError, ValueError):
        outcome = "failed"
        raise
    finally:
        elapsed = monotonic() - started
        if elapsed >= 2 or outcome in ("timeout", "failed"):
            logging.getLogger(__name__).warning(
                "bili_read kind=%s stage=%s outcome=%s elapsed_ms=%d",
                kind,
                stage,
                outcome,
                elapsed * 1000,
            )


def identity(platform: Platform, data: Document) -> Verdict:
    code = data.get("code" if platform == "bilibili" else "status_code")
    if type(code) is not int:
        return Verdict.UNKNOWN
    if platform == "bilibili" and code == -101:
        return Verdict.EXPIRED
    if code != 0:
        return Verdict.UNKNOWN
    if platform == "bilibili":
        profile = obj(data.get("data"))
        if profile.get("isLogin") is True and decimal_id(profile.get("mid")):
            return Verdict.VALID
    else:
        user = obj(data.get("user")) or obj(obj(data.get("data")).get("user"))
        if (
            decimal_id(user.get("uid"))
            and isinstance(user.get("sec_uid"), str)
            and user.get("sec_uid")
        ):
            return Verdict.VALID
    return Verdict.UNKNOWN


def identity_diagnostic(platform: Platform, data: Document) -> str:
    """身份响应只输出固定分类，不记录响应正文、账号或动态字段值。"""
    code = data.get("code" if platform == "bilibili" else "status_code")
    if type(code) is not int:
        return "status_invalid"
    if platform == "bilibili":
        if code == -101:
            return "authorization_expired"
        if code != 0:
            return "status_nonzero"
        profile = obj(data.get("data"))
        if profile.get("isLogin") is not True:
            return "login_not_confirmed"
        return "identity_incomplete" if not decimal_id(profile.get("mid")) else "valid"
    if code != 0:
        return "status_nonzero"
    user = obj(data.get("user")) or obj(obj(data.get("data")).get("user"))
    if not user:
        return "user_missing"
    if not decimal_id(user.get("uid")):
        return "uid_invalid"
    if not isinstance(user.get("sec_uid"), str) or not user.get("sec_uid"):
        return "sec_uid_invalid"
    return "valid"


async def document(response: Response | None) -> Document:
    if response is None or response.status != 200 or response.request.redirected_from:
        raise OSError("首方响应不可用")
    return obj(await response.json())


def _check_bilibili_access(status: int, retry_after: str | None) -> None:
    if status == 401:
        raise Unauthorized
    if status == 403:
        raise SessionBlocked("PERMISSION_DENIED", platform="bilibili")
    if status in (412, 429):
        raise Limited(retry_after)


class OfflineRoute:
    """合成响应只允许成功或中止，不向测试回调提供直连或重定向入口。"""

    def __init__(self, route: Route, target: Pin):
        self._route = route
        self.target = target
        self.url = route.request.url

    async def cookie(self) -> str | None:
        return await self._route.request.header_value("cookie")

    async def abort(self) -> None:
        await self._route.abort()

    async def fulfill(
        self,
        *,
        body: str | None = None,
        content_type: str | None = None,
        json: object | None = None,
        cors: bool = False,
    ) -> None:
        await self._route.fulfill(
            status=200,
            body=body,
            content_type=content_type,
            json=json,
            headers={"access-control-allow-origin": "*"} if cors else None,
        )


type ManualSource = Callable[[DouyinScan, ManualSession], Awaitable[None]]
type Intercept = Callable[[OfflineRoute], Awaitable[None]] | Path


type Capture = Callable[[BrowserRequest, bytes], None]


async def controlled(
    route: Route,
    platform: Platform,
    path: Path,
    capture: Capture | None,
    *,
    scope: str | None = None,
    manual: ManualSession | None = None,
) -> None:
    request = route.request
    # 只有官方文档实际引用的静态资源才走匿名出口，不能用作业务接口。
    if platform == "bilibili" and request.resource_type in {
        "script",
        "stylesheet",
        "font",
        "image",
    }:
        if request.method != "GET" or not allowed(platform, request.frame.url):
            await route.abort()
            return
        try:
            reply, body = await exchange(
                Request(platform=platform, url=request.url, resource="asset"), path
            )
            await route.fulfill(status=200, headers=reply, body=body)
        except (OSError, ValueError, asyncio.IncompleteReadError):
            await route.abort()
        return
    submit = challenge_submit(platform, request.url)
    extra = followup(platform, request.url)
    form = extra == FORM
    challenge = submit or challenge_read(platform, request.url) or extra is not None
    image = bool(
        scope and request.resource_type == "image" and image_candidate(platform, request.url)
    )
    if (challenge or image) and (
        not scope
        or request.method != ("POST" if submit or form else "GET")
        or request.redirected_from
        or (extra in PAGE_SCRIPTS and request.resource_type != "script")
        or (
            challenge
            and extra not in PAGE_SCRIPTS
            and request.resource_type not in {"xhr", "fetch"}
        )
        or request.frame.parent_frame is not None
        or request.frame.url != LOGIN["douyin"]
    ):
        await route.abort()
        return
    if not (
        image or challenge or permitted(platform, request.url)
    ) or request.resource_type not in {
        "document",
        "script",
        "stylesheet",
        "font",
        "xhr",
        "fetch",
        "image",
    }:
        await route.abort()
        return
    try:
        raw = await request.all_headers()
        if form and CREDENTIAL_HEADERS.intersection(raw):
            logging.getLogger(__name__).warning("douyin_exchange rejected=credentialed_form")
            await route.abort()
            return
        headers: dict[str, str] = {
            k: raw[k]
            for k in ("cookie", "accept", "user-agent", "referer", "origin", "accept-language")
            if k in raw
        }
        if image:
            headers = {}
        if challenge:
            headers.pop("cookie", None)
            if headers.get("origin", DY if extra in PAGE_SCRIPTS else "") != DY:
                await route.abort()
                return
        submission = None
        if extra:
            if not manual or manual.active:
                await route.abort()
                return
            manual.lease.check()
        if submit or form:
            payload = request.post_data_buffer
            if not payload or len(payload) > 16384:
                logging.getLogger(__name__).warning("douyin_submit rejected=body")
                await route.abort()
                return
            if not manual or (submit and not manual.consume_submission()):
                logging.getLogger(__name__).warning("douyin_submit rejected=grant")
                await route.abort()
                return
            logging.getLogger(__name__).warning(
                "dy_flow run=%s step=%s",
                manual.diagnostic,
                "form_to_gateway" if form else "challenge_to_gateway",
            )
            submission = base64.b64encode(payload).decode("ascii")
            headers["content-type"] = raw.get("content-type", "")
            if form and CSRF_HEADER in raw:
                headers[CSRF_HEADER] = raw[CSRF_HEADER]
        reply, body = await exchange(
            Request(
                submission=submission,
                platform=platform,
                url=request.url,
                headers=headers,
                scope=scope if challenge or image else None,
            ),
            path,
        )
        if DIRECT_STATUS_HEADER in reply:
            status = reply[DIRECT_STATUS_HEADER]
            if (
                platform != "bilibili"
                or request.url.partition("?")[0] not in BILI_STATUS_ENDPOINTS
                or status not in ("401", "403", "412", "429")
            ):
                raise OSError("未识别的读取状态")
            # 只还原受控出口确认的 HTTP 状态，不把私有通道字段交给页面。
            cooldown = reply.get("retry-after", "")
            await route.fulfill(
                status=int(status),
                headers={"retry-after": cooldown} if cooldown.isdigit() else {},
                json={},
            )
            return
        if submit and manual:
            result = verification_result(body)
            if result == "code_201_success" and manual.checking:
                manual.confirmed_submission = request
            logging.getLogger(__name__).warning(
                "dy_flow run=%s step=http_200 result=%s",
                manual.diagnostic,
                result,
            )
        if extra and manual:
            logging.getLogger(__name__).warning(
                "dy_flow run=%s step=%s result=%s",
                manual.diagnostic,
                {
                    FORM: "form_gateway_response",
                    HOME_SCRIPT: "home_script_response",
                    PASSPORT_SCRIPT: "passport_script_response",
                }.get(extra, "script_gateway_response"),
                verification_result(body) if form else "read",
            )
        if capture is not None and not challenge and not image:
            capture(request, body)
        await route.fulfill(status=200, headers=reply, body=body)
    except (OSError, ValueError, asyncio.IncompleteReadError, Rejected):
        if extra:
            logging.getLogger(__name__).warning("douyin_exchange rejected=followup")
        if submit:
            logging.getLogger(__name__).warning("douyin_submit rejected=exchange")
        await route.abort()


class BrowserAdapter:
    def __init__(
        self,
        browser: Browser,
        *,
        resolve: Resolver | None,
        intercept: Intercept,
        offline_manual: ManualSource | None = None,
        douyin_direct: DouyinDirect | None = None,
        requests: APIRequest | None = None,
    ):
        if isinstance(intercept, Path) != (resolve is None):
            raise ValueError("出口和合成解析器不得混用")
        if offline_manual is not None and isinstance(intercept, Path):
            raise ValueError("合成操作源禁止使用平台出口")
        self.offline_manual = offline_manual
        self.browser = browser
        self.requests = requests
        self.douyin = DouyinSession(
            browser, intercept.with_name("scan.sock") if isinstance(intercept, Path) else None
        )
        self.intercept = intercept
        self.resolve = resolve
        self.douyin_direct = douyin_direct
        self._direct_success: set[str] = set()
        self._json_cleanup = ReadCleanup()
        # 两个轮询各有主备探测，另给身份和取流留出余量。创建至关闭共用上限。
        self._json_slots = asyncio.BoundedSemaphore(8)

    async def drain_reads(self) -> None:
        await asyncio.gather(self._json_cleanup.drain(), self.douyin.page_cleanup.drain())

    @asynccontextmanager
    async def _browser_context(
        self, kind: _BiliRead | None, create: Callable[[], Awaitable[BrowserContext]]
    ) -> AsyncIterator[BrowserContext]:
        if kind is None:
            ctx = await create()
            try:
                yield ctx
            finally:
                await ctx.close()
            return

        await self._json_slots.acquire()
        try:
            ctx = await _bili_step(kind, "context", create())
        except BaseException:
            self._json_slots.release()
            raise

        async def finish() -> None:
            try:
                await _bili_step(kind, "close", ctx.close())
            finally:
                self._json_slots.release()

        try:
            yield ctx
        finally:
            await self._json_cleanup.close(ctx, finish)

    def _direct_outcome(self, kind: str, reason: str | None = None) -> None:
        logger = logging.getLogger(__name__)
        if reason is None:
            if kind not in self._direct_success:
                self._direct_success.add(kind)
                logger.info("douyin_transport kind=%s source=direct outcome=ok", kind)
            return
        logger.warning(
            "douyin_transport kind=%s source=direct outcome=fallback reason=%s", kind, reason
        )

    @asynccontextmanager
    async def context(
        self,
        platform: Platform,
        state: bytes | None = None,
        *,
        capture: Capture | None = None,
        manual: ManualSession | None = None,
        json_read: Literal["identity", "room"] | None = None,
    ) -> AsyncIterator[BrowserContext]:
        scope = secrets.token_hex(16) if manual and platform == "douyin" and state is None else None
        retired = False

        async def guard(route: Route) -> None:
            if (
                retired
                or route.request.redirected_from
                or (
                    route.request.method != "GET"
                    and not (
                        isinstance(self.intercept, Path)
                        and scope
                        and route.request.method == "POST"
                        and (
                            challenge_submit(platform, route.request.url)
                            or followup(platform, route.request.url) == FORM
                        )
                    )
                )
            ):
                await route.abort()
                return
            if isinstance(self.intercept, Path):
                await controlled(
                    route,
                    platform,
                    self.intercept,
                    capture,
                    scope=scope,
                    manual=manual,
                )
                return
            if self.resolve is None:
                await route.abort()
                return
            try:
                target = await pin(platform, route.request.url, self.resolve)
            except OSError:
                await route.abort()
                return
            await self.intercept(OfflineRoute(route, target))

        try:
            saved = (
                _validated_storage(platform, state, cookies_only=json_read is not None)
                if state is not None
                else None
            )
            if (
                platform == "douyin"
                and isinstance(self.intercept, Path)
                and (saved or manual or capture)
            ):
                raise OSError("正式授权访问须经抖音会话管理器")
            async with self._browser_context(
                json_read,
                lambda: self.browser.new_context(
                    storage_state=saved,
                    service_workers="block",
                    accept_downloads=False,
                    offline=True,
                ),
            ) as ctx:
                count_activity("browser.contexts")
                await ctx.route("**/*", guard)
                await ctx.route_web_socket("**/*", lambda socket: socket.close())
                # 扫码首页、资料和身份/房间导航都经过同一受控出口。
                ctx.set_default_timeout(
                    BILIBILI_READ_TIMEOUT * 1000 if platform == "bilibili" else 8000
                )
                try:
                    yield ctx
                finally:
                    retired = True
        except (Error, ValueError, TypeError, KeyError, AttributeError):
            raise OSError("平台浏览器响应不可用") from None

    async def scan(self, platform: Platform, publish: Callable[[bytes | None], None]) -> bytes:
        manual = publish.manual if isinstance(publish, ScanOutput) else None
        if platform == "douyin" and isinstance(self.intercept, Path):
            return await self.douyin.scan(publish, manual)
        async with self.context(platform, manual=manual) as ctx:
            page = await ctx.new_page()
            count_activity("browser.pages")
            if platform == "douyin":
                scan = DouyinScan(page, publish)
                if self.offline_manual and isinstance(publish, ScanOutput) and publish.manual:

                    async def offer() -> None:
                        assert self.offline_manual
                        assert publish.manual
                        await self.offline_manual(scan, publish.manual)

                    return await scan.run(self.browser, offer=offer)
                return await scan.run(self.browser)
            await page.goto(LOGIN[platform], wait_until="domcontentloaded")
            qr = page.locator(
                ".login-scan__qrcode, .login-scan-box img, .qrcode-img img, .login-scan-box canvas"
            ).first
            previous = b""
            while True:
                # 扫码确认后官网可能立即跳往业务首页。只接收原平台的登录态，
                # 不加载跳转目标，候选凭据仍须在新上下文通过官方身份复验。
                if previous:
                    cookies = await ctx.cookies([LOGIN[platform]])
                    if any(c["name"] == COOKIE[platform] and c["value"] for c in cookies):
                        return json.dumps(await ctx.storage_state(), separators=(",", ":")).encode()
                if not allowed(platform, page.url):
                    raise OSError("扫码页面来源不符")
                if await qr.is_visible():
                    try:
                        png = await qr.screenshot(type="png", timeout=3000)
                    except Error:
                        if not previous or page.is_closed():
                            raise
                        await asyncio.sleep(0.25)
                        continue
                    if png != previous and len(png) <= 512 * 1024:
                        publish(png)
                        previous = png
                await asyncio.sleep(1)

    async def _get(
        self, platform: Platform, state: bytes, url: str, endpoint: str | None = None
    ) -> Document:
        if not allowed(platform, url):
            raise OSError("来源不符")
        if platform == "douyin" and isinstance(self.intercept, Path):
            return await self.douyin.read(state, url, endpoint)
        # Chromium 可能在跨域响应完成后立即移除调试协议中的正文。
        # 只在本次上下文保留第一个精确匹配的 JSON 候选，并等待浏览器确认交付。
        captured: dict[BrowserRequest, bytes] = {}

        def capture(request: BrowserRequest, body: bytes) -> None:
            if not captured and endpoint and request.url.split("?")[0] == endpoint:
                captured[request] = body

        json_read: Literal["identity", "room"] | None = None
        target = url.partition("?")[0]
        if platform == "bilibili" and endpoint is None and target in BILI_STATUS_ENDPOINTS:
            json_read = "identity" if target == BILI_IDENTITY_ENDPOINT else "room"
        async with self.context(platform, state, capture=capture, json_read=json_read) as ctx:
            page = await _bili_step(json_read, "page", ctx.new_page())
            count_activity("browser.pages")
            response: Response | None
            if endpoint:
                async with page.expect_response(
                    lambda r: r.url.split("?")[0] == endpoint
                ) as result:
                    await page.goto(url, wait_until="domcontentloaded")
                response = await result.value
            elif platform == "bilibili":
                # 身份及房间只读接口经受控出口返回，页面不能先于出口放弃响应。
                try:
                    response = await _bili_step(
                        json_read, "response", page.goto(url, wait_until="domcontentloaded")
                    )
                except PlaywrightTimeoutError:
                    raise PollTemporary("NAV_TIMEOUT") from None
            else:
                response = await page.goto(url, wait_until="domcontentloaded")
            if not allowed(platform, page.url):
                raise OSError("页面来源不符")
            if response and not response.request.redirected_from:
                if platform == "bilibili" and url.partition("?")[0] in BILI_STATUS_ENDPOINTS:
                    _check_bilibili_access(response.status, response.headers.get("retry-after"))
                elif response.status == 401:
                    raise Unauthorized
            if endpoint and isinstance(self.intercept, Path):
                if response is None or response.status != 200 or response.request.redirected_from:
                    raise OSError("身份响应不可用")
                await response.finished()
                body = captured.pop(response.request, None)
                if response.request.failure or not body:
                    raise OSError("身份响应未交付")
                if (
                    not response.headers.get("content-type", "")
                    .lower()
                    .startswith("application/json")
                ):
                    raise OSError("身份响应格式不符")
                if platform == "bilibili" and (
                    response.headers.get("access-control-allow-origin")
                    != "https://space.bilibili.com"
                    or response.headers.get("access-control-allow-credentials") != "true"
                ):
                    raise OSError("空间响应来源不符")
                data = obj(json.loads(body))
            else:
                data = await _bili_step(json_read, "body", document(response))
            if platform == "bilibili" and type(data.get("code")) is int and data["code"] == -101:
                raise SessionBlocked("EXPIRED", platform=platform)
            return data

    async def verify(self, platform: Platform, storage_state: bytes) -> Verdict | VerifiedNickname:
        try:
            if platform == "bilibili":
                data = await self._get(platform, storage_state, BILI_IDENTITY_ENDPOINT)
                if data.get("code") in (-412, -509):
                    raise Limited()
            else:
                data = await self._get(
                    platform, storage_state, DY + "/", DY + "/aweme/v1/web/user/profile/self/"
                )
            verdict = identity(platform, data)
            if verdict is not Verdict.VALID:
                logging.getLogger(__name__).warning(
                    "identity_check platform=%s outcome=%s detail=%s",
                    platform,
                    verdict.value.lower(),
                    identity_diagnostic(platform, data),
                )
                return verdict
            if platform == "bilibili":
                raw = obj(data.get("data")).get("uname")
            else:
                user = obj(data.get("user")) or obj(obj(data.get("data")).get("user"))
                raw = user.get("nickname")
            name = mask_nickname(raw)
            return VerifiedNickname(name) if name else verdict
        except Unauthorized:
            return Verdict.EXPIRED
        except SessionBlocked as exc:
            if str(exc) == "EXPIRED" and exc.platform == platform:
                return Verdict.EXPIRED
            if str(exc) == "PERMISSION_DENIED" and exc.platform == platform:
                return Verdict.PERMISSION_DENIED
            raise
        except (Limited, PollTemporary, VerificationStopped):
            raise
        except OSError as exc:
            observed = getattr(exc, "reason", None)
            known = {
                "无法确认抖音二维码来源或显示状态": "page_invalid",
                "抖音未返回预期的业务响应": "response_missing",
                "抖音响应格式不符": "response_format",
                "抖音业务请求失败": "business_failed",
                "抖音浏览器响应不可用": "browser_error",
                "平台浏览器响应不可用": "browser_error",
                "首方响应不可用": "response_unavailable",
                "页面来源不符": "origin_mismatch",
                "平台要求本人完成安全验证": "challenge_required",
                "无法确认唯一的验证页面": "challenge_ambiguous",
                "验证页面已变更": "challenge_changed",
            }
            detail = (
                "response_unavailable"
                if isinstance(exc, TimeoutError)
                else f"observation_{observed}"
                if isinstance(observed, str) and re.fullmatch(r"[a-z_]{1,32}", observed)
                else known.get(str(exc), "identity_response_invalid")
            )
            logging.getLogger(__name__).warning(
                "identity_check platform=%s outcome=unknown detail=%s",
                platform,
                detail,
            )
            return Verdict.UNKNOWN

    async def resolve_profile(self, platform: Platform, url: str) -> str:
        if not isinstance(self.intercept, Path):
            raise OSError("分享短链出口未配置")
        _, target = await exchange(
            Request(platform=platform, url=url.split("#", 1)[0], resource="share"), self.intercept
        )
        return target.decode("ascii")

    async def _space(self, mid: str, state: bytes) -> Document:
        if not decimal_id(mid):
            raise ValueError("无效 UID")
        try:
            result = await self._get(
                "bilibili",
                state,
                "https://space.bilibili.com/" + mid,
                BILI + "/x/space/wbi/acc/info",
            )
        except OSError:
            logging.getLogger(__name__).warning("bili_profile stage=delivery_failed")
            raise
        data = obj(result.get("data"))
        if (
            type(result.get("code")) is not int
            or result.get("code") != 0
            or decimal_id(data.get("mid")) != mid
        ):
            code = result.get("code")
            logging.getLogger(__name__).warning(
                "bili_profile stage=identity_failed code=%s",
                code if type(code) is int and abs(code) <= 99999 else "unknown",
            )
            raise OSError("空间身份未确认")
        return data

    async def user_id(self, platform: Platform, external_uid: str, state: bytes) -> str:
        return (await self.profile_identity(platform, external_uid, state)).uid

    async def profile_identity(
        self, platform: Platform, external_uid: str, state: bytes
    ) -> ProfileIdentity:
        if platform == "bilibili":
            user = await self._space(external_uid, state)
            return ProfileIdentity(
                external_uid,
                public_profile(user.get("name")),
                decimal_id(obj(user.get("live_room")).get("roomid")),
            )
        user, uid = await self._douyin_profile(external_uid, state)
        return ProfileIdentity(uid, public_profile(user.get("nickname"), user.get("unique_id")))

    async def _douyin_profile(self, external_uid: str, state: bytes) -> tuple[Document, str]:
        if not re.fullmatch("[A-Za-z0-9_-]+", external_uid):
            raise ValueError("无效抖音主页")
        result = await self._get(
            "douyin", state, DY + "/user/" + external_uid, DY + "/aweme/v1/web/user/profile/other/"
        )
        user = obj(result.get("user"))
        uid = decimal_id(user.get("uid"))
        if (
            type(result.get("status_code")) is not int
            or result.get("status_code") != 0
            or user.get("sec_uid") != external_uid
            or not uid
        ):
            raise OSError("抖音身份未确认")
        return user, uid

    async def avatar_source(
        self, platform: Platform, external: str, uid: str | None, state: bytes
    ) -> tuple[str, dict[str, str]]:
        if platform == "bilibili":
            user = await self._space(external, state)
            face = user.get("face")
            if isinstance(face, str):
                url = face.removeprefix("http://")
                if url != face:
                    url = "https://" + url
                if resource_url(url):
                    return url, public_profile(user.get("name"))
        else:
            user, actual = await self._douyin_profile(external, state)
            if actual != uid:
                raise LookupError
            for field in ("avatar_thumb", "avatar_medium", "avatar_larger"):
                urls = obj(user.get(field)).get("url_list")
                if isinstance(urls, list):
                    for url in urls:
                        if isinstance(url, str) and resource_url(url):
                            return url, public_profile(user.get("nickname"), user.get("unique_id"))
        raise LookupError

    async def avatar_png(self, platform: Platform, url: str) -> bytes:
        if not resource_url(url):
            raise LookupError
        if not isinstance(self.intercept, Path):
            raise OSError("头像出口未配置")
        if platform == "douyin":
            headers, body = await self.douyin.public_image(url)
        else:
            headers, body = await exchange(
                Request(platform=platform, url=url, resource="avatar"), self.intercept
            )
        return await self.thumbnail(
            platform, headers.get("content-type", "").split(";")[0].lower(), body
        )

    async def thumbnail(self, platform: Platform, mime: str, body: bytes) -> bytes:
        if (
            mime not in ("image/jpeg", "image/png", "image/webp")
            or not 0 < len(body) <= 2 * 1024 * 1024
        ):
            raise OSError("头像类型或大小无效")
        async with self.context(platform) as ctx:
            page = await ctx.new_page()
            count_activity("browser.pages")
            data = await page.evaluate(
                """async ([mime,encoded]) => {
                const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
                const img = await createImageBitmap(new Blob([bytes], {type:mime}));
                if (img.width > 4096 || img.height > 4096) return null;
                const canvas = document.createElement('canvas');
                canvas.width = canvas.height = 128;
                const w = img.width, h = img.height, size = Math.min(w,h);
                canvas.getContext('2d').drawImage(img,(w-size)/2,(h-size)/2,size,size,0,0,128,128);
                return canvas.toDataURL('image/png').split(',')[1];
            }""",
                [mime, base64.b64encode(body).decode("ascii")],
            )
            if not isinstance(data, str) or len(data) > 128 * 1024:
                raise OSError("头像尺寸无效")
            return base64.b64decode(data, validate=True)

    @asynccontextmanager
    async def _play_request(
        self, kind: _BiliRead, saved: StorageState, proxy: ProxySettings
    ) -> AsyncIterator[APIRequestContext]:
        # 正式 Collector 注入同一 Playwright 驱动。旧嵌入入口仍走隔离的浏览器上下文。
        if self.requests is None:
            async with self._browser_context(
                kind,
                lambda: self.browser.new_context(
                    storage_state=saved,
                    proxy=proxy,
                    accept_downloads=False,
                    service_workers="block",
                ),
            ) as ctx:
                count_activity("browser.contexts")
                yield ctx.request
            return
        # 不共用 Cookie 容器或响应缓存。关闭完成前仍占用同一批读取名额。
        await self._json_slots.acquire()
        try:
            request = await _bili_step(
                kind,
                "context",
                self.requests.new_context(
                    storage_state=saved,
                    proxy=proxy,
                    max_redirects=0,
                ),
            )
        except BaseException:
            self._json_slots.release()
            raise

        async def dispose() -> None:
            try:
                await _bili_step(kind, "close", request.dispose())
            finally:
                self._json_slots.release()

        try:
            count_activity("browser.request_contexts")
            yield request
        finally:
            await self._json_cleanup.close(request, dispose)

    async def play_status(self, room_id: str, state: bytes) -> Document:
        """只读取授权房间状态，不跟随重定向，不获取媒体。"""
        if not decimal_id(room_id) or not isinstance(self.intercept, Path):
            raise ValueError("无效直播间或出口")
        url = (
            f"https://{BILI_LIVE}/xlive/web-room/v2/index/getRoomPlayInfo"
            f"?room_id={room_id}&protocol=0%2C1&format=0%2C1%2C2&codec=0%2C1&qn={_BILI_ORIGINAL_QN}&platform=web&ptype=8"
        )
        return await self._play_api(room_id, state, url)

    async def play_backup(self, room_id: str, state: bytes) -> Document:
        """常态录制专用。仅在主接口已确认房间和权限后按需调用。"""
        if not decimal_id(room_id) or not isinstance(self.intercept, Path):
            raise ValueError("无效直播间或出口")
        url = (
            f"https://{BILI_LIVE}/room/v1/Room/playUrl"
            f"?cid={room_id}&qn={_BILI_ORIGINAL_QN}&platform=web&https_url_req=1"
        )
        return await self._play_api(room_id, state, url)

    async def _play_api(self, room_id: str, state: bytes, url: str) -> Document:
        if not isinstance(self.intercept, Path):
            raise ValueError("无效直播出口")
        try:
            kind: _BiliRead = (
                "play_backup" if url.partition("?")[0].endswith("/playUrl") else "play_info"
            )
            saved = _validated_storage("bilibili", state, cookies_only=True)
            async with (
                browser_proxy(
                    self.intercept.with_name("scan.sock"), only_host=BILI_LIVE.encode("ascii")
                ) as proxy,
                self._play_request(kind, saved, proxy) as request,
            ):
                response = await _bili_step(
                    kind,
                    "response",
                    request.get(
                        url,
                        timeout=BILIBILI_PLAY_TIMEOUT * 1000,
                        max_redirects=0,
                        headers={
                            "Referer": "https://live.bilibili.com/" + room_id,
                            "Origin": "https://live.bilibili.com",
                        },
                    ),
                )
                _check_bilibili_access(response.status, response.headers.get("retry-after"))
                if temporary := temporary_http_error(response.status):
                    raise temporary
                if response.status in (404, 410):
                    raise ConnectionError("播放接口暂不可用")
                if response.status != 200:
                    raise OSError("直播状态请求失败")
                data = await _bili_step(kind, "body", response.json())
                if not isinstance(data, dict):
                    raise OSError("直播状态响应异常")
                return data
        except PlaywrightTimeoutError:
            raise PollTemporary("NO_RESPONSE") from None
        except Error as exc:
            if any(
                code in str(exc)
                for code in (
                    "net::ERR_CONNECTION_RESET",
                    "net::ERR_CONNECTION_CLOSED",
                    "net::ERR_CONNECTION_TIMED_OUT",
                    "net::ERR_NETWORK_CHANGED",
                    "net::ERR_TIMED_OUT",
                )
            ):
                raise PollTemporary("NETWORK_INTERRUPTED") from None
            raise OSError("直播状态读取失败") from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise OSError("直播状态读取失败") from None

    async def bilibili_room(self, room_id: str, state: bytes) -> Document:
        room = decimal_id(room_id)
        if not room:
            raise ValueError("无效 B站房间号")
        try:
            return await self._get(
                "bilibili",
                state,
                ROOM_ENDPOINT + "?room_id=" + room,
            )
        except Error:
            raise OSError("直播间信息读取失败") from None

    async def douyin_enter(self, room: str, state: bytes) -> Document:
        from finintel.auth.douyin_session import ENTER

        if not decimal_id(room):
            raise ValueError("无效抖音直播间")
        if self.douyin_direct is not None:
            try:
                data = await self.douyin_direct.enter(room, state)
            except DirectFallback as exc:
                self._direct_outcome("enter", exc.reason)
            else:
                raw = obj(data.get("data")).get("data")
                valid = (
                    isinstance(raw, list)
                    and len(raw) == 1
                    and isinstance(raw[0], dict)
                    and type(raw[0].get("status")) is int
                )
                # 仅用字段形状判断是否允许交给严格解析器；主播、场次和访问限制仍由录制门禁核验。
                if valid:
                    self._direct_outcome("enter")
                    return data
                self._direct_outcome("enter", "schema")
        return await self.douyin.read(state, REFERER + room, ENTER)

    async def douyin_status(self, uid: str, state: bytes) -> Document:
        if not decimal_id(uid):
            raise ValueError("无效 UID")
        if self.douyin_direct is not None:
            try:
                data = await self.douyin_direct.status(uid, state)
            except DirectFallback as exc:
                self._direct_outcome("status", exc.reason)
            else:
                if parse_douyin_status(data, uid).error is None:
                    self._direct_outcome("status")
                    return data
                self._direct_outcome("status", "schema")
        return await self._get(
            "douyin",
            state,
            STATUS_ENDPOINT + f"?user_ids={uid}&aid=6383&distribution_scenes=254&channel=test",
        )

    async def douyin_reflow(self, room_id: str, sec_uid: str, state: bytes) -> Document:
        if not decimal_id(room_id) or not re.fullmatch("[A-Za-z0-9_-]+", sec_uid):
            raise ValueError("无效房间")
        if self.douyin_direct is not None:
            try:
                data = await self.douyin_direct.reflow(room_id, sec_uid, state)
            except DirectFallback as exc:
                self._direct_outcome("reflow", exc.reason)
            else:
                if parse_douyin_reflow(data, sec_uid, room_id).error is None:
                    self._direct_outcome("reflow")
                    return data
                self._direct_outcome("reflow", "schema")
        return await self._get(
            "douyin",
            state,
            REFLOW_ENDPOINT
            + f"?room_id={room_id}&sec_user_id={sec_uid}&live_id=1&type_id=0&app_id=1128",
        )


async def browser_collector(
    runtime: RuntimeContext,
    adapter: BrowserAdapter,
    *,
    douyin_direct: bool = False,
    bilibili_direct: bool = False,
) -> CollectorAuth:
    sessions = await runtime.platform_sessions(
        adapter, douyin_direct=douyin_direct, bilibili_direct=bilibili_direct
    )
    adapter.douyin.require_lease = True
    return CollectorAuth(
        runtime.database,
        sessions,
        ScanSessions(runtime.database, sessions, adapter),
        verification=adapter.douyin.verification,
        reset_douyin=adapter.douyin.reset,
        accounts=AccountStore(runtime.database, sessions, adapter),
        avatars=Avatars(runtime.database, sessions, adapter),
    )
