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

from playwright.async_api import Browser, BrowserContext, Error, Response, Route, StorageState

from finintel.auth.douyin_scan import LOGIN, DouyinScan
from finintel.auth.egress import allowed, avatar_url
from finintel.auth.gateway import Request, exchange
from finintel.auth.handoff import BusinessVerification, ManualSession, Rejected
from finintel.auth.platform_sessions import SessionBlocked, Unauthorized, douyin_guard
from finintel.auth.poll_errors import Limited, VerificationStopped
from finintel.auth.scan_network import browser_proxy

type Document = dict[str, object]
ENTER = "https://live.douyin.com/webcast/room/web/enter/"
SELF = LOGIN + "aweme/v1/web/user/profile/self/"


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
                ctx.set_default_timeout(15000)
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
        self.pending: dict[tuple[int, bytes, str, str | None], asyncio.Future[Document | None]] = {}
        self.browser = browser
        self.lock = asyncio.Lock()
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
        if not self.path or not avatar_url("douyin", url):
            raise OSError("无效头像来源")
        epoch = self.epoch
        async with self.lock:
            await self._check(epoch)
            result = await exchange(
                Request(platform="douyin", url=url), self.path.with_name("egress.sock")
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
            scan = DouyinScan(page, publish, manual=manual, native=True)
            state = douyin_state(await scan.run(self.browser))
            self.guest.key = hashlib.sha256(state).digest()
            return state

    async def reset(self) -> None:
        self.epoch += 1
        self.verification.close()
        await self.guest.close()
        await self.account.close()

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
                if profile.key != key:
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
                            await page.close()
                    except (Error, asyncio.CancelledError):
                        await profile.close()
                        raise

    async def read(self, state: bytes, url: str, endpoint: str | None = None) -> Document:
        """同授权同目标只共享在途结果。等待者取消不影响正在操作的页面。"""
        if endpoint == ENTER:
            rid = url.removeprefix("https://live.douyin.com/")
            if rid == url or not rid.isascii() or not rid.isdecimal():
                raise OSError("抖音直播间无效")
        elif not allowed("douyin", url) or (endpoint and not endpoint.startswith(LOGIN)):
            raise OSError("抖音目标来源不符")
        identity = url == LOGIN and endpoint == SELF
        epoch = self.epoch
        key = (epoch, hashlib.sha256(state).digest(), url, endpoint)
        shared = self.pending.get(key)
        if shared is not None:
            data = await asyncio.shield(shared)
            await self._check(epoch, identity=identity)
            if data is None:
                raise OSError("同一抖音请求未完成")
            return deepcopy(data)
        shared = asyncio.get_running_loop().create_future()
        self.pending[key] = shared
        try:
            async with self._use(state, identity=identity) as ctx:
                for attempt in range(2):
                    await self._check(epoch, identity=identity)
                    response = await self._visit(ctx, url, endpoint, allow_home=attempt == 0)
                    if response is not None:
                        break
                if response is None:
                    raise VerificationStopped("抖音未返回业务结果")
            await self._check(epoch, identity=identity)
            shared.set_result(deepcopy(response))
            return response
        finally:
            self.pending.pop(key, None)
            if not shared.done():
                shared.set_result(None)

    async def _handoff(self, observer: DouyinScan) -> None:
        try:
            async with asyncio.timeout(75):
                observer.manual = await self.verification.offer()
                await observer.guard()
        except (Rejected, TimeoutError):
            raise VerificationStopped("本人验证未完成") from None
        finally:
            self.verification.close()
            observer.manual = None

    async def _visit(
        self, ctx: BrowserContext, url: str, endpoint: str | None, *, allow_home: bool
    ) -> Document | None:
        """返回 None 仅代表交接后仍未取得原结果，调用方可重试一次只读访问。"""
        epoch = self.epoch
        page = await ctx.new_page()
        observer = DouyinScan(page, lambda _: None, native=True, read_url=url)
        results: list[Response] = []

        def receive(response: Response) -> None:
            if (
                (response.url.split("?")[0] == endpoint if endpoint else response.url == url)
                and (
                    endpoint != ENTER
                    or parse_qs(urlsplit(response.url).query, keep_blank_values=True).get("web_rid")
                    == [url.rsplit("/", 1)[1]]
                )
                and response.request.method == "GET"
                and response.frame == page.main_frame
                and not response.from_service_worker
                and not response.request.redirected_from
                and (
                    response.status in (401, 429)
                    or response.headers.get("content-type", "").split(";")[0].strip().lower()
                    == "application/json"
                    or response.headers.get("x-vc-bdturing-parameters")
                )
            ):
                results[:] = [response]

        if endpoint == ENTER:
            # 播放器不得另开上游。只接收官网页面的房间响应。
            async def restrict(route: Route) -> None:
                req = route.request
                if req.method == "GET" and (
                    req.url == url
                    or req.url.split("?")[0] == ENTER
                    or (
                        req.resource_type in ("script", "stylesheet", "font", "image")
                        and req.url.startswith("https://")
                        and not urlsplit(req.url)
                        .path.lower()
                        .endswith((".flv", ".m3u8", ".ts", ".m4s", ".mp4"))
                    )
                ):
                    await route.continue_()
                else:
                    await route.abort()

            await page.route("**/*", restrict)
        page.on("response", receive)
        loop = asyncio.get_running_loop()
        resumed = False
        blocked = False
        try:
            try:
                first = await page.goto(url, wait_until="commit")
            except Error:
                # Chromium 对空正文的错误页可能在收到响应头后中止导航。
                if (
                    results
                    and results[-1].status == 401
                    and not results[-1].headers.get("x-vc-bdturing-parameters")
                ):
                    raise Unauthorized from None
                if results and results[-1].status == 429:
                    raise Limited(results[-1].headers.get("retry-after")) from None
                raise
            if first and first.status == 429:
                raise Limited(first.headers.get("retry-after"))
            deadline = loop.time() + 15
            while loop.time() < deadline:
                observer.check_page()
                if not observer.pending and await observer.challenge_target():
                    if resumed or not allow_home:
                        raise VerificationStopped("抖音再次要求本人验证")
                    results.clear()
                    await self._handoff(observer)
                    resumed = True
                    blocked = False
                    deadline = loop.time() + 3
                    continue
                if results and not observer.pending:
                    current = results.pop()
                    if current.status == 429:
                        raise Limited(current.headers.get("retry-after"))
                    if current.headers.get("x-vc-bdturing-parameters"):
                        blocked = True
                        deadline = min(deadline, loop.time() + 3)
                        continue
                    if current.status == 401:
                        raise Unauthorized
                    payload = await current.json()
                    observer.check_page()
                    if observer.pending or await observer.challenge_target():
                        continue
                    if not isinstance(payload, dict):
                        raise OSError("抖音响应格式不符")
                    if verification_required(payload):
                        # 官网可能先返回接口提示，随后再挂载验证控件。
                        blocked = True
                        deadline = min(deadline, loop.time() + 3)
                    elif current.status == 200:
                        return payload
                    else:
                        raise OSError("抖音业务请求失败")
                await asyncio.sleep(0.15)
        finally:
            await page.close()
        if blocked:
            if url == LOGIN or resumed or not allow_home:
                raise VerificationStopped("未出现可操作的抖音验证控件")
            # 不使用接口内的地址或票据。只在相同上下文查看官方首页。
            await self._check(epoch)
            await self._official_challenge(ctx)
        elif not resumed:
            raise OSError("抖音未返回预期的业务响应")
        return None

    async def _official_challenge(self, ctx: BrowserContext) -> None:
        page = await ctx.new_page()
        observer = DouyinScan(page, lambda _: None, native=True, read_url=LOGIN)
        try:
            await page.goto(LOGIN, wait_until="commit")
            end = asyncio.get_running_loop().time() + 10
            while asyncio.get_running_loop().time() < end:
                observer.check_page()
                if not observer.pending and await observer.challenge_target():
                    await self._handoff(observer)
                    return
                await asyncio.sleep(0.15)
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
