"""抖音上下文在 Collector 内驻留，页面和交接权仅属于当前操作。"""

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error,
    Response,
    Route,
    StorageState,
)
from playwright.async_api import Request as BrowserRequest
from playwright.async_api import TimeoutError as BrowserTimeout

from finintel.auth.douyin_scan import LOGIN, DouyinScan, InvalidObservation
from finintel.auth.egress import allowed, resource_url
from finintel.auth.gateway import Request, exchange
from finintel.auth.handoff import BusinessVerification, ManualSession, Rejected
from finintel.auth.live_endpoints import ENTER_ENDPOINT, REFERER
from finintel.auth.platform_sessions import SessionBlocked, Unauthorized, douyin_guard
from finintel.auth.poll_errors import EnterUnavailable, Limited, PollTemporary, VerificationStopped
from finintel.auth.read_cleanup import ReadCleanup
from finintel.auth.read_timeouts import (
    DOUYIN_NAVIGATION_TIMEOUT,
    DOUYIN_PAGE_OBSERVE_SECONDS,
    note_verification_interrupted,
    verification_interrupted,
)
from finintel.auth.scan_network import browser_proxy
from finintel.collection.rooms import decimal_id
from finintel.heartbeat import count_activity

type Document = dict[str, object]
type SharedRead = Document | Callable[[], Exception] | None
ENTER = ENTER_ENDPOINT
SELF = LOGIN + "aweme/v1/web/user/profile/self/"
# 官网可能先返回验证提示，随后才挂载可操作控件。
CHALLENGE_RENDER_SECONDS = 10.0
# 身份首页脚本启动可能晚于旧的 15 秒观察窗；仍短于 140 秒总时限。
IDENTITY_OBSERVE_SECONDS = float(DOUYIN_PAGE_OBSERVE_SECONDS)
IDENTITY_PENDING_SECONDS = 10.0
# 补读也要经过 scan.sock 建连和浏览器 TLS，不能早于回环代理超时。
IDENTITY_FETCH_SECONDS = float(DOUYIN_NAVIGATION_TIMEOUT)
IDENTITY_BODY_SECONDS = 2.0
IDENTITY_FETCH = (
    "() => {"
    " const query = new URLSearchParams({"
    ' device_platform: "webapp", aid: "6383", channel: "channel_pc_web",'
    ' publish_video_strategy_type: "2", pc_client_type: "1",'
    ' version_code: "170400", version_name: "17.4.0", cookie_enabled: "true",'
    ' platform: "PC"'
    " });"
    ' void fetch("/aweme/v1/web/user/profile/self/?" + query.toString(),'
    ' {credentials: "same-origin", redirect: "error", priority: "high"}).catch(() => {});'
    " }"
)


def same_read_target(actual: str, expected: str) -> bool:
    """只比较官方只读目标的来源和路径，忽略查询串和末尾斜线差异。"""
    left, right = urlsplit(actual), urlsplit(expected)
    return (
        left.scheme == right.scheme
        and left.netloc == right.netloc
        and left.path.rstrip("/") == right.path.rstrip("/")
    )


def observe_seconds(*, enter: bool, identity: bool) -> float:
    return IDENTITY_OBSERVE_SECONDS if enter or identity else 15.0


def is_identity_endpoint(endpoint: str | None) -> bool:
    """身份复核只认官方 profile/self 路径。"""
    if not endpoint:
        return False
    return urlsplit(endpoint).path.rstrip("/") == "/aweme/v1/web/user/profile/self"


def _identity_read(url: str, endpoint: str | None) -> bool:
    """只有内部固定的官网首页及本人接口可在签发业务租约前核验身份。"""
    return url == LOGIN and endpoint == SELF


def identity_payload_ready(payload: Document) -> bool:
    """补读结果必须带齐登录用户，避免把缺参业务码当成身份结论。"""
    if verification_required(payload):
        return True
    if type(payload.get("status_code")) is not int or payload.get("status_code") != 0:
        return False
    user = payload.get("user")
    if not isinstance(user, dict) or not user:
        data = payload.get("data")
        user = data.get("user") if isinstance(data, dict) else None
    if not isinstance(user, dict):
        return False
    uid, sec_uid = user.get("uid"), user.get("sec_uid")
    return decimal_id(uid) is not None and isinstance(sec_uid, str) and bool(sec_uid)


def challenge_deadline(now: float, deadline: float) -> float:
    """验证提示出现后，给当前页足够时间挂载可操作控件。"""
    return max(deadline, now + CHALLENGE_RENDER_SECONDS)


def open_official_challenge(*, blocked: bool, resumed: bool, allow_home: bool) -> bool:
    """当前页没有可操作控件时，允许再打开一次官方首页查找验证。"""
    return blocked and allow_home and not resumed


def douyin_state(state: bytes) -> bytes:
    """官网可能加载第三方资源，候选凭据仅携带抖音自己的会话数据。"""
    saved: StorageState = json.loads(state)
    cookies = [
        cookie
        for cookie in saved["cookies"]
        if cookie["domain"].lstrip(".") in {"douyin.com", "www.douyin.com"}
    ]
    if not any(c["name"] == "sessionid" and c["value"] for c in cookies):
        raise OSError("缺少抖音登录状态")
    origins = [entry for entry in saved["origins"] if entry["origin"] == LOGIN.rstrip("/")]
    return json.dumps({"cookies": cookies, "origins": origins}, separators=(",", ":")).encode()


def _room_asset(url: str, kind: str) -> bool:
    if not url.startswith("https://"):
        return False
    parts = urlsplit(url)
    path = parts.path.lower()
    if path.endswith((".flv", ".m3u8", ".ts", ".m4s", ".mp4", ".mpd", ".aac", ".webm")):
        return False
    if kind in ("script", "stylesheet", "font", "image"):
        return True
    # 播放页会通过 fetch 预加载静态模块，不能只按 script 类型识别。
    return (
        kind in ("fetch", "xhr", "other")
        and resource_url(url)
        and path.endswith((".js", ".mjs", ".wasm", ".css", ".json"))
    )


class Profile:
    def __init__(self) -> None:
        self.stack = AsyncExitStack()
        self.context: BrowserContext | None = None
        self.key: bytes | None = None

    async def close(self) -> None:
        self.context = None
        self.key = None
        with suppress(Error):
            await self.stack.aclose()

    async def open(
        self, browser: Browser, path: Path, saved: StorageState | None
    ) -> BrowserContext:
        if self.context is None:
            async with AsyncExitStack() as stack:
                proxy = await stack.enter_async_context(browser_proxy(path))
                ctx = await browser.new_context(
                    proxy=proxy,
                    storage_state=saved,
                    service_workers="block",
                    accept_downloads=False,
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                )
                stack.push_async_callback(ctx.close)
                count_activity("browser.contexts")
                ctx.set_default_timeout(DOUYIN_NAVIGATION_TIMEOUT * 1000)
                self.stack = stack.pop_all()
                self.context = ctx
            logging.getLogger(__name__).info("douyin_context created")
        else:
            logging.getLogger(__name__).info("douyin_context reused")
        return self.context


class DouyinSession:
    def __init__(self, browser: Browser, path: Path | None) -> None:
        self.path = path
        self.require_lease = False
        self.pending: dict[tuple[int, bytes, str, str | None], asyncio.Future[SharedRead]] = {}
        self.browser = browser
        self.lock = asyncio.Lock()
        # 同一会话复用浏览器上下文。下一页、扫码或重试必须等上一页真正关闭。
        self.page_cleanup = ReadCleanup()
        self.guest = Profile()
        self.account = Profile()
        self.verification = BusinessVerification()
        self.epoch = 0

    async def _check(self, epoch: int, *, identity: bool = False) -> None:
        check = douyin_guard.get()
        if check:
            await check()
        elif self.require_lease and not identity:
            raise SessionBlocked("MISSING", platform="douyin")
        if self.epoch != epoch:
            raise OSError("抖音授权已变更")

    async def public_image(self, url: str) -> tuple[dict[str, str], bytes]:
        if not self.path or not resource_url(url):
            raise OSError("无效头像来源")
        epoch = self.epoch
        async with self.lock:
            await self._check(epoch)
            result = await exchange(
                Request(platform="douyin", url=url, resource="avatar"),
                self.path.with_name("egress.sock"),
            )
            await self._check(epoch)
            return result

    async def scan(
        self, publish: Callable[[bytes | None], None], manual: ManualSession | None
    ) -> bytes:
        if manual is None:
            raise OSError("扫码缺少本人操作权")
        async with self._use(None) as ctx:
            page = await ctx.new_page()
            count_activity("browser.pages")
            scan = DouyinScan(page, publish, manual=manual, native=True)
            state = douyin_state(await scan.run(self.browser))
            self.guest.key = hashlib.sha256(state).digest()
            return state

    async def reset(self) -> None:
        self.epoch += 1
        self.verification.close()
        await self.guest.close()
        await self.account.close()
        await self.page_cleanup.drain()

    @asynccontextmanager
    async def _use(
        self, state: bytes | None, *, identity: bool = False
    ) -> AsyncIterator[BrowserContext]:
        if self.path is None:
            raise OSError("没有抖音浏览器出口")
        epoch = self.epoch
        saved: StorageState | None = None
        if state is not None:
            try:
                saved = json.loads(douyin_state(state))
            except (ValueError, KeyError, TypeError, AttributeError):
                raise OSError("抖音授权格式错误") from None
        async with self.lock:
            await self.page_cleanup.drain()
            if epoch != self.epoch:
                raise OSError("抖音授权已变更")
            if state is None:
                profile = self.guest
                if profile.context and (
                    profile.key
                    or any(
                        c["name"] == "sessionid" and c["value"]
                        for c in await profile.context.cookies(["https://www.douyin.com/"])
                    )
                ):
                    await profile.close()
            else:
                await self._check(epoch, identity=identity)
                key = hashlib.sha256(state).digest()
                if self.guest.key == key:
                    await self.account.close()
                    self.account, self.guest = self.guest, Profile()
                profile = self.account
                if (identity and profile.context is not None) or profile.key != key:
                    # 身份端点不再随长期页面上下文重复触发；每次从已保存凭证建立隔离上下文。
                    # _use 全程持有 self.lock，关闭期间没有同平台业务页面在使用该上下文。
                    await profile.close()
                profile.key = key
            try:
                ctx = await profile.open(self.browser, self.path, saved)
                if self.epoch != epoch or ctx.pages:
                    await profile.close()
                    raise OSError("抖音会话已变更")
                yield ctx
                if self.epoch != epoch:
                    raise OSError("抖音授权已变更")
            except (Error, ValueError, TypeError, KeyError, AttributeError):
                raise OSError("抖音浏览器响应不可用") from None
            finally:
                self.verification.close()
                if profile.context:
                    try:
                        for page in profile.context.pages:
                            if not self.page_cleanup.pending(page):
                                await page.close()
                    except (Error, asyncio.CancelledError):
                        await profile.close()
                        raise

    async def read(self, state: bytes, url: str, endpoint: str | None = None) -> Document:
        """同授权同目标只共享在途结果。等待者取消不影响正在操作的页面。"""
        if endpoint == ENTER:
            rid = url.removeprefix(REFERER)
            if rid == url or not rid.isascii() or not rid.isdecimal():
                raise OSError("抖音直播间无效")
        elif not allowed("douyin", url) or (endpoint and not endpoint.startswith(LOGIN)):
            raise OSError("抖音目标来源不符")
        identity = _identity_read(url, endpoint)
        epoch = self.epoch
        key = (epoch, hashlib.sha256(state).digest(), url, endpoint)
        shared = self.pending.get(key)
        if shared is not None:
            data = await asyncio.shield(shared)
            await self._check(epoch, identity=identity)
            if callable(data):
                raise data()
            if data is None:
                raise OSError("同一抖音请求未完成")
            return deepcopy(data)
        shared = asyncio.get_running_loop().create_future()
        self.pending[key] = shared
        try:
            async with self._use(state, identity=identity) as ctx:
                for attempt in range(2):
                    if attempt:
                        await self.page_cleanup.drain()
                    await self._check(epoch, identity=identity)
                    try:
                        response = await self._visit(ctx, url, endpoint, allow_home=attempt == 0)
                    except (PollTemporary, InvalidObservation) as exc:
                        # 首页未响应、超时、断网或临时服务故障共用一次只读重试。
                        # 业务读取、限频、验证和明确失效不在此重试。
                        if identity and attempt == 0:
                            reason = (
                                exc.reason.lower() if isinstance(exc, PollTemporary) else exc.reason
                            )
                            logging.getLogger(__name__).warning(
                                "douyin_identity stage=retry reason=%s", reason
                            )
                            continue
                        raise
                    if response is not None:
                        break
                if response is None:
                    raise VerificationStopped("抖音未返回业务结果")
            await self._check(epoch, identity=identity)
            shared.set_result(deepcopy(response))
            return response
        # 轮询和续录可能合用浏览器请求。每位等待者重新检查授权后只接收
        # 独立的固定分类，不传递原异常栈，也不把限流、验证或拒绝当成网络重试。
        except (
            asyncio.CancelledError,
            PollTemporary,
            EnterUnavailable,
            InvalidObservation,
            Limited,
            VerificationStopped,
            Unauthorized,
        ) as exc:
            # _visit / _use 在 finally 中等待关页时也可能被取消。已经取得的
            # 限流或拒绝仍要告知等待者，原任务则继续传播自身的取消信号。
            outcome = exc.__context__ if isinstance(exc, asyncio.CancelledError) else exc
            if isinstance(outcome, (PollTemporary, EnterUnavailable, InvalidObservation)):
                kind, reason = type(outcome), outcome.reason
                shared.set_result(lambda: kind(reason))
            elif isinstance(outcome, Limited):
                delay = outcome.delay

                def limited() -> Limited:
                    failure = Limited()
                    failure.delay = delay
                    return failure

                shared.set_result(limited)
            elif isinstance(outcome, (VerificationStopped, Unauthorized)):
                shared.set_result(type(outcome))
            elif isinstance(exc, asyncio.CancelledError) and verification_interrupted():
                shared.set_result(VerificationStopped)
            else:
                shared.set_result(lambda: PollTemporary("NETWORK_INTERRUPTED"))
            raise
        finally:
            self.pending.pop(key, None)
            if not shared.done():
                shared.set_result(None)

    async def _handoff(self, observer: DouyinScan, *, identity: bool) -> None:
        completed = False
        try:
            async with asyncio.timeout(75):
                observer.manual = await self.verification.offer(identity=identity)
                await observer.guard()
                completed = True
        except (Rejected, TimeoutError):
            raise VerificationStopped("本人验证未完成") from None
        finally:
            self.verification.close(completed=completed)
            observer.manual = None

    async def _visit(
        self, ctx: BrowserContext, url: str, endpoint: str | None, *, allow_home: bool
    ) -> Document | None:
        """返回 None 仅代表交接后仍未取得原结果，调用方可重试一次只读访问。"""
        epoch = self.epoch
        page = await ctx.new_page()
        count_activity("browser.pages")
        observer = DouyinScan(page, lambda _: None, native=True, read_url=url)
        results: list[Response] = []
        loop = asyncio.get_running_loop()
        response_ready = asyncio.Event()
        received_at = 0.0

        enter = endpoint == ENTER
        identity = is_identity_endpoint(endpoint)
        sent = False
        rejected = False
        identity_sent = False
        identity_pending = False
        ready_at: float | None = None
        retired = False

        def ready(_: object) -> None:
            nonlocal ready_at
            ready_at = asyncio.get_running_loop().time()

        def note_request(request: BrowserRequest) -> None:
            nonlocal identity_sent, identity_pending
            if (
                identity
                and request.method == "GET"
                and request.frame == page.main_frame
                and endpoint is not None
                and same_read_target(request.url, endpoint)
            ):
                identity_sent = True
                identity_pending = True

        def receive(response: Response) -> None:
            nonlocal rejected, identity_pending, received_at
            target = endpoint or url
            matched = same_read_target(response.url, target) if endpoint else response.url == url
            if not matched:
                return
            if identity:
                identity_pending = False
            if (
                response.request.method != "GET"
                or response.from_service_worker
                or response.frame != page.main_frame
                or response.request.redirected_from
                or (
                    enter
                    and parse_qs(urlsplit(response.url).query, keep_blank_values=True).get(
                        "web_rid"
                    )
                    != [url.rsplit("/", 1)[1]]
                )
            ):
                rejected = True
                return
            mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if (
                response.status in (401, 429)
                or response.headers.get("x-vc-bdturing-parameters")
                or mime == "application/json"
                or (
                    enter
                    and (
                        response.status >= 400
                        or (mime.startswith("application/") and mime.endswith("+json"))
                    )
                )
            ):
                if results and (
                    enter
                    or results[0].status in (401, 429)
                    or results[0].headers.get("x-vc-bdturing-parameters")
                ):
                    return
                results[:] = [response]
                received_at = loop.time()
                response_ready.set()
            else:
                rejected = True

        if enter:
            page.on("domcontentloaded", ready)

            async def restrict(route: Route) -> None:
                nonlocal sent
                req = route.request
                if not retired and req.method == "GET":
                    if req.url.split("?")[0] == ENTER:
                        sent = True
                        await route.fallback()
                        return
                    if req.url == url or _room_asset(req.url, req.resource_type):
                        await route.fallback()
                        return
                await route.abort()

            await page.route("**/*", restrict)
        if identity:
            page.on("request", note_request)
        page.on("response", receive)
        resumed = False
        blocked = False
        invalid_before_close = False
        first_failure_before_close: str | None = None
        had_results = False
        try:
            try:
                first = await page.goto(url, wait_until="commit")
            except BrowserTimeout:
                if enter and allow_home and not results and not rejected and not observer.invalid:
                    raise EnterUnavailable("ENTER_NAV_TIMEOUT") from None
                if not enter and not results and not observer.invalid:
                    raise PollTemporary("NAV_TIMEOUT") from None
                raise
            except Error as exc:
                # Chromium 对空正文的错误页可能在收到响应头后中止导航。
                if (
                    results
                    and results[-1].status == 401
                    and not results[-1].headers.get("x-vc-bdturing-parameters")
                ):
                    raise Unauthorized from None
                if results and results[-1].status == 429:
                    raise Limited(results[-1].headers.get("retry-after")) from None
                if (
                    not enter
                    and not results
                    and not observer.invalid
                    and any(
                        code in str(exc)
                        for code in (
                            "net::ERR_CONNECTION_RESET",
                            "net::ERR_CONNECTION_CLOSED",
                            "net::ERR_CONNECTION_TIMED_OUT",
                            "net::ERR_NETWORK_CHANGED",
                            "net::ERR_TIMED_OUT",
                        )
                    )
                ):
                    raise PollTemporary("NETWORK_INTERRUPTED") from None
                raise
            if first and first.status == 429:
                raise Limited(first.headers.get("retry-after"))
            if enter and first and first.headers.get("x-vc-bdturing-parameters"):
                blocked = True
            if enter and first and first.status >= 400 and not blocked:
                if first.status == 401:
                    raise Unauthorized
                raise EnterUnavailable(
                    "ENTER_SERVER_ERROR"
                    if allow_home and first.status in (502, 503, 504)
                    else "ENTER_REJECTED"
                )
            # 保留提前收到的响应。页面就绪后给足 20 秒，慢资源不能无限延后截止点。
            deadline = loop.time() + observe_seconds(enter=enter, identity=identity)
            fetched = False
            extended = False
            while True:
                # 响应回调与页面检查可能在同一次调度中跨过截止点。只给窗口内
                # 已收到的身份响应一次有界读取机会，不延长等候新响应的时间。
                while loop.time() < deadline or (
                    identity
                    and results
                    and not observer.pending
                    and received_at <= deadline
                    and loop.time() < deadline + IDENTITY_BODY_SECONDS
                ):
                    response_ready.clear()
                    if enter and not resumed and not blocked and ready_at is not None:
                        deadline = min(deadline, ready_at + 20)
                    observer.check_page()
                    if not observer.pending and await observer.challenge_target():
                        if resumed or not allow_home:
                            raise VerificationStopped("抖音再次要求本人验证")
                        results.clear()
                        logging.getLogger(__name__).warning("douyin_verify stage=handoff")
                        blocked = True
                        await self._handoff(observer, identity=_identity_read(url, endpoint))
                        resumed = True
                        blocked = False
                        deadline = loop.time() + 10
                        continue
                    if results and not observer.pending:
                        current = results.pop()
                        if current.status == 429:
                            raise Limited(current.headers.get("retry-after"))
                        if current.headers.get("x-vc-bdturing-parameters"):
                            blocked = True
                            deadline = challenge_deadline(loop.time(), deadline)
                            continue
                        if current.status == 401:
                            raise Unauthorized
                        if (
                            not enter
                            and not blocked
                            and not resumed
                            and current.status in (502, 503, 504)
                        ):
                            raise PollTemporary("SERVER_ERROR")
                        if (
                            enter
                            and not blocked
                            and not resumed
                            and allow_home
                            and not rejected
                            and current.status in (502, 503, 504)
                        ):
                            raise EnterUnavailable("ENTER_SERVER_ERROR")
                        if (
                            enter
                            and current.status >= 400
                            and not current.headers.get("content-type", "")
                            .lower()
                            .startswith("application/json")
                        ):
                            raise EnterUnavailable("ENTER_REJECTED")
                        try:
                            # 首部已到而正文停滞也属于本轮观察，不能阻塞整轮身份复核。
                            if identity:
                                body_end = max(deadline, received_at + IDENTITY_BODY_SECONDS)
                                async with asyncio.timeout_at(body_end):
                                    payload = await current.json()
                            else:
                                payload = await current.json()
                        except TimeoutError:
                            if not identity:
                                raise
                            if blocked or resumed:
                                raise VerificationStopped("抖音未返回业务结果") from None
                            logging.getLogger(__name__).warning(
                                "douyin_identity stage=body_timeout"
                            )
                            raise PollTemporary("NO_RESPONSE") from None
                        except (Error, ValueError):
                            if enter:
                                raise EnterUnavailable("ENTER_INVALID") from None
                            raise
                        observer.check_page()
                        if observer.pending or await observer.challenge_target():
                            continue
                        if not isinstance(payload, dict):
                            if enter:
                                raise EnterUnavailable("ENTER_INVALID")
                            raise OSError("抖音响应格式不符")
                        if verification_required(payload):
                            # 官网可能先返回接口提示，随后再挂载验证控件。
                            blocked = True
                            deadline = challenge_deadline(loop.time(), deadline)
                        elif current.status == 200 or (enter and 200 <= current.status < 300):
                            if (
                                identity
                                and (fetched or payload.get("status_code") == 0)
                                and not identity_payload_ready(payload)
                            ):
                                logging.getLogger(__name__).warning(
                                    "douyin_identity stage=%s",
                                    "page_fetch_rejected" if fetched else "identity_incomplete",
                                )
                                continue
                            return payload
                        else:
                            if enter:
                                raise EnterUnavailable("ENTER_REJECTED")
                            raise OSError("抖音业务请求失败")
                    # 本人验证仍定期检查。目标到达立即唤醒，避免在最后 150ms 丢弃响应。
                    with suppress(TimeoutError):
                        async with asyncio.timeout_at(min(deadline, loop.time() + 0.15)):
                            await response_ready.wait()
                if (
                    identity
                    and identity_pending
                    and not fetched
                    and not extended
                    and not results
                    and not blocked
                    and not resumed
                    and not observer.invalid
                ):
                    extended = True
                    logging.getLogger(__name__).warning("douyin_identity stage=request_pending")
                    deadline = loop.time() + IDENTITY_PENDING_SECONDS
                    continue
                if (
                    identity
                    and not fetched
                    and not results
                    and not blocked
                    and not resumed
                    and not observer.invalid
                ):
                    fetched = True
                    logging.getLogger(__name__).warning(
                        "douyin_identity stage=%s",
                        "no_request" if not identity_sent else "no_response",
                    )
                    logging.getLogger(__name__).warning("douyin_identity stage=page_fetch")
                    deadline = loop.time() + IDENTITY_FETCH_SECONDS
                    # 响应从监听器按来源及请求校验。脚本启动也要计入观察期限，
                    # 否则挂起的 fetch 会耗尽整轮身份复核，连第二次机会都没有。
                    try:
                        async with asyncio.timeout_at(deadline):
                            await page.evaluate(IDENTITY_FETCH)
                    except (Error, TimeoutError) as exc:
                        logging.getLogger(__name__).warning(
                            "douyin_identity stage=%s",
                            "fetch_start_timeout"
                            if isinstance(exc, TimeoutError)
                            else "fetch_start_failed",
                        )
                    continue
                break
        except asyncio.CancelledError:
            if blocked:
                note_verification_interrupted()
            raise
        finally:
            # 主动关页也会触发 close 监听器。先保存页面真实状态，避免把本地主动关闭
            # 误分类成平台要求验证或无法确认页面。
            invalid_before_close = observer.invalid
            first_failure_before_close = observer.first_failure
            had_results = bool(results)
            retired = True
            if blocked or resumed:
                # 本人验证及后续官方页面的交接仍须同步完成。
                await page.close()
            else:
                await self.page_cleanup.close(page, page.close)
        if blocked:
            if not open_official_challenge(blocked=blocked, resumed=resumed, allow_home=allow_home):
                raise VerificationStopped("未出现可操作的抖音验证控件")
            # 身份复核本身就在首页。首次页面可能早于验证 Cookie 或控件挂载，
            # 因此即使当前地址已是官方首页，也再打开一次固定首页查找可操作验证。
            logging.getLogger(__name__).warning("douyin_verify stage=homepage")
            await self._check(epoch, identity=_identity_read(url, endpoint))
            try:
                await self._official_challenge(ctx, identity=_identity_read(url, endpoint))
            except asyncio.CancelledError:
                note_verification_interrupted()
                raise
        elif not resumed:
            if enter:
                if rejected or not allow_home:
                    raise EnterUnavailable("ENTER_MISMATCH")
                raise EnterUnavailable("ENTER_NO_RESPONSE" if sent else "ENTER_NOT_SENT")
            if not invalid_before_close and not had_results:
                if identity and rejected:
                    raise InvalidObservation("response_rejected")
                if identity:
                    logging.getLogger(__name__).warning(
                        "douyin_identity stage=%s",
                        "response_timeout" if identity_pending else "no_usable_response",
                    )
                raise PollTemporary("NO_RESPONSE")
            raise InvalidObservation(first_failure_before_close or "response_pending")
        return None

    async def _official_challenge(self, ctx: BrowserContext, *, identity: bool) -> None:
        page = await ctx.new_page()
        count_activity("browser.pages")
        observer = DouyinScan(page, lambda _: None, native=True, read_url=LOGIN)
        try:
            await page.goto(LOGIN, wait_until="commit")
            end = asyncio.get_running_loop().time() + 10
            while asyncio.get_running_loop().time() < end:
                observer.check_page()
                if not observer.pending and await observer.challenge_target():
                    logging.getLogger(__name__).warning("douyin_verify stage=handoff")
                    await self._handoff(observer, identity=identity)
                    return
                await asyncio.sleep(0.15)
            logging.getLogger(__name__).warning("douyin_verify stage=page_missing")
            raise VerificationStopped("抖音未提供可操作的验证页面")
        finally:
            await page.close()


def verification_required(payload: Document) -> bool:
    for obj in (payload, payload.get("data")):
        if not isinstance(obj, dict):
            continue
        if obj.get("verify_required") is True or obj.get("captcha_required") is True:
            return True
        for field in ("status_msg", "message", "description"):
            message = obj.get(field)
            if isinstance(message, str) and any(
                term in message
                for term in ("请完成安全验证", "请完成下列验证", "请拖动滑块", "需要安全验证")
            ):
                return True
    return False
