"""Collector 专用的首方页面适配器。浏览器保持离线，仅显式装配私有出口或合成拦截器。"""

import asyncio
import base64
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Error, Response, Route, StorageState
from playwright.async_api import Request as BrowserRequest

from finintel.app_runtime import RuntimeContext
from finintel.auth.avatars import Avatars
from finintel.auth.channel import CollectorAuth
from finintel.auth.douyin_scan import DouyinScan
from finintel.auth.egress import HOSTS, Pin, Resolver, avatar_url, challenge_read, pin
from finintel.auth.egress import allowed as allowed
from finintel.auth.gateway import Request, exchange, permitted
from finintel.auth.handoff import ManualSession
from finintel.auth.nickname import VerifiedNickname, mask_nickname
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import Verdict
from finintel.auth.scan_sessions import ScanOutput, ScanSessions
from finintel.collection.accounts import AccountStore
from finintel.collection.rooms import decimal_id

BILI = "https://api.bilibili.com"
DY = "https://www.douyin.com"
LOGIN = {"bilibili": "https://passport.bilibili.com/login", "douyin": DY + "/"}
COOKIE = {"bilibili": "SESSDATA", "douyin": "sessionid"}
type Document = dict[str, object]


def obj(value: object) -> Document:
    return value if isinstance(value, dict) else {}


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


async def document(response: Response | None) -> Document:
    if response is None or response.status != 200 or response.request.redirected_from:
        raise OSError("首方响应不可用")
    return obj(await response.json())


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
    manual_scan: bool = False,
) -> None:
    request = route.request
    challenge = challenge_read(platform, request.url)
    if challenge and (
        not manual_scan
        or request.method != "GET"
        or request.redirected_from
        or request.resource_type not in {"xhr", "fetch"}
        or request.frame.parent_frame is not None
        or request.frame.url != LOGIN["douyin"]
    ):
        await route.abort()
        return
    if not (challenge or permitted(platform, request.url)) or request.resource_type not in {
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
        headers: dict[str, str] = {
            k: raw[k]
            for k in ("cookie", "accept", "user-agent", "referer", "origin", "accept-language")
            if k in raw
        }
        if challenge:
            headers.pop("cookie", None)
            if headers.get("origin") != DY:
                await route.abort()
                return
        reply, body = await exchange(
            Request(platform=platform, url=request.url, headers=headers), path
        )
        if capture is not None and not challenge:
            capture(request, body)
        await route.fulfill(status=200, headers=reply, body=body)
    except (OSError, ValueError, asyncio.IncompleteReadError):
        await route.abort()


class BrowserAdapter:
    def __init__(
        self,
        browser: Browser,
        *,
        resolve: Resolver | None,
        intercept: Intercept,
        offline_manual: ManualSource | None = None,
    ):
        if isinstance(intercept, Path) != (resolve is None):
            raise ValueError("出口和合成解析器不得混用")
        if offline_manual is not None and isinstance(intercept, Path):
            raise ValueError("合成操作源禁止使用平台出口")
        self.offline_manual = offline_manual
        self.browser = browser
        self.intercept = intercept
        self.resolve = resolve

    @asynccontextmanager
    async def context(
        self,
        platform: Platform,
        state: bytes | None = None,
        *,
        capture: Capture | None = None,
        manual_scan: bool = False,
    ) -> AsyncIterator[BrowserContext]:
        async def guard(route: Route) -> None:
            if route.request.redirected_from or route.request.method != "GET":
                await route.abort()
                return
            if isinstance(self.intercept, Path):
                await controlled(
                    route,
                    platform,
                    self.intercept,
                    capture,
                    manual_scan=manual_scan and state is None,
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
            saved: StorageState | None = json.loads(state) if state is not None else None
            if state is not None and saved is None:
                raise ValueError
            if saved is not None:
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
            ctx = await self.browser.new_context(
                storage_state=saved, service_workers="block", accept_downloads=False, offline=True
            )
            try:
                await ctx.route("**/*", guard)
                await ctx.route_web_socket("**/*", lambda socket: socket.close())
                ctx.set_default_timeout(8000)
                yield ctx
            finally:
                await ctx.close()
        except (Error, ValueError, TypeError, KeyError, AttributeError):
            raise OSError("平台浏览器响应不可用") from None

    async def scan(self, platform: Platform, publish: Callable[[bytes | None], None]) -> bytes:
        manual = publish.manual if isinstance(publish, ScanOutput) else None
        async with self.context(
            platform, manual_scan=platform == "douyin" and manual is not None
        ) as ctx:
            page = await ctx.new_page()
            if platform == "douyin":
                scan = DouyinScan(
                    page, publish, manual=manual if isinstance(self.intercept, Path) else None
                )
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
        # Chromium 可能在跨域响应完成后立即移除调试协议中的正文。
        # 只在本次上下文保留第一个精确匹配的 JSON 候选，并等待浏览器确认交付。
        captured: dict[BrowserRequest, bytes] = {}

        def capture(request: BrowserRequest, body: bytes) -> None:
            if not captured and endpoint and request.url.split("?")[0] == endpoint:
                captured[request] = body

        async with self.context(platform, state, capture=capture) as ctx:
            page = await ctx.new_page()
            response: Response | None
            if endpoint:
                async with page.expect_response(
                    lambda r: r.url.split("?")[0] == endpoint
                ) as result:
                    await page.goto(url, wait_until="domcontentloaded")
                response = await result.value
            else:
                response = await page.goto(url, wait_until="domcontentloaded")
            if not allowed(platform, page.url):
                raise OSError("页面来源不符")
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
                return obj(json.loads(body))
            return await document(response)

    async def verify(self, platform: Platform, storage_state: bytes) -> Verdict | VerifiedNickname:
        try:
            if platform == "bilibili":
                data = await self._get(platform, storage_state, BILI + "/x/web-interface/nav")
            else:
                data = await self._get(
                    platform, storage_state, DY + "/", DY + "/aweme/v1/web/user/profile/self/"
                )
            verdict = identity(platform, data)
            if verdict is not Verdict.VALID:
                return verdict
            if platform == "bilibili":
                raw = obj(data.get("data")).get("uname")
            else:
                user = obj(data.get("user")) or obj(obj(data.get("data")).get("user"))
                raw = user.get("nickname")
            name = mask_nickname(raw)
            return VerifiedNickname(name) if name else verdict
        except OSError:
            return Verdict.UNKNOWN

    async def _space(self, mid: str, state: bytes) -> Document:
        if not decimal_id(mid):
            raise ValueError("无效 UID")
        result = await self._get(
            "bilibili", state, "https://space.bilibili.com/" + mid, BILI + "/x/space/wbi/acc/info"
        )
        data = obj(result.get("data"))
        if (
            type(result.get("code")) is not int
            or result.get("code") != 0
            or decimal_id(data.get("mid")) != mid
        ):
            raise OSError("空间身份未确认")
        return data

    async def user_id(self, platform: Platform, external_uid: str, state: bytes) -> str:
        if platform == "bilibili":
            await self._space(external_uid, state)
            return external_uid
        _, uid = await self._douyin_profile(external_uid, state)
        return uid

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
    ) -> str:
        if platform == "bilibili":
            face = (await self._space(external, state)).get("face")
            if isinstance(face, str):
                url = face.removeprefix("http://")
                if url != face:
                    url = "https://" + url
                if avatar_url(platform, url):
                    return url
        else:
            user, actual = await self._douyin_profile(external, state)
            if actual != uid:
                raise LookupError
            for field in ("avatar_thumb", "avatar_medium", "avatar_larger"):
                urls = obj(user.get(field)).get("url_list")
                if isinstance(urls, list):
                    for url in urls:
                        if isinstance(url, str) and avatar_url(platform, url):
                            return url
        raise LookupError

    async def avatar_png(self, platform: Platform, url: str) -> bytes:
        if not avatar_url(platform, url):
            raise LookupError
        if not isinstance(self.intercept, Path):
            raise OSError("头像出口未配置")
        headers, body = await exchange(Request(platform=platform, url=url), self.intercept)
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

    async def bilibili_room(self, mid: str, state: bytes) -> Document:
        space = await self._space(mid, state)
        room = decimal_id(obj(space.get("live_room")).get("roomid"))
        if not room:
            return {}
        return await self._get(
            "bilibili", state, "https://api.live.bilibili.com/room/v1/Room/get_info?room_id=" + room
        )

    async def douyin_status(self, uid: str, state: bytes) -> Document:
        if not decimal_id(uid):
            raise ValueError("无效 UID")
        return await self._get(
            "douyin",
            state,
            "https://live.douyin.com/webcast/distribution/check_user_live_status/"
            f"?user_ids={uid}&aid=6383&distribution_scenes=254&channel=test",
        )

    async def douyin_reflow(self, room_id: str, sec_uid: str, state: bytes) -> Document:
        if not decimal_id(room_id) or not re.fullmatch("[A-Za-z0-9_-]+", sec_uid):
            raise ValueError("无效房间")
        return await self._get(
            "douyin",
            state,
            "https://webcast.amemv.com/webcast/room/reflow/info/"
            f"?room_id={room_id}&sec_user_id={sec_uid}&live_id=1&type_id=0&app_id=1128",
        )


async def browser_collector(runtime: RuntimeContext, adapter: BrowserAdapter) -> CollectorAuth:
    sessions = await runtime.platform_sessions(adapter)
    return CollectorAuth(
        runtime.database,
        sessions,
        ScanSessions(runtime.database, sessions, adapter),
        accounts=AccountStore(runtime.database, sessions, adapter),
        avatars=Avatars(runtime.database, sessions, adapter),
    )
