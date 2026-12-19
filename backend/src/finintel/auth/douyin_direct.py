"""抖音固定官方只读端点的受控签名传输。

本模块只生成请求描述并交给私有出口完成 DNS、TLS、对端和响应边界检查。
查询串、Cookie、签名和媒体地址均不写日志，也不进入业务表。
"""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlencode

from finintel.auth.douyin_ab_sign import a_bogus_sign
from finintel.auth.douyin_session import douyin_state, verification_required
from finintel.auth.gateway import (
    DIRECT_CHALLENGE_HEADER,
    DIRECT_STATUS_HEADER,
    Request,
)
from finintel.auth.gateway import exchange as gateway_exchange
from finintel.auth.poll_errors import Limited, PollTemporary

type Document = dict[str, object]
type Signer = Callable[[str, str], str]
type Sender = Callable[[Request], Awaitable[tuple[dict[str, str], bytes]]]
type Sleeper = Callable[[float], Awaitable[None]]

WEB_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/116.0.5845.97 Safari/537.36 "
    "Core/1.116.567.400 QQBrowser/19.7.6764.400"
)
APP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0"
)
STATUS_ENDPOINT = "https://live.douyin.com/webcast/distribution/check_user_live_status/"
ENTER_ENDPOINT = "https://live.douyin.com/webcast/room/web/enter/"
REFLOW_ENDPOINT = "https://webcast.amemv.com/webcast/room/reflow/info/"
REFERER = "https://live.douyin.com/"
# 真实平台偶发在状态已为 LIVE 后让首次 reflow 返回瞬时业务拒绝；同一监控
# 观测最多等待两秒再复核一次。其他失败和第二次业务拒绝仍立即回退。
REFLOW_RETRY_SECONDS = 2.0

# Cookie 名使用 RFC 6265 引用的 HTTP token 字符；值必须是可直接放进请求头的
# 可打印 ASCII，且不能包含分隔 Cookie 的分号。
_COOKIE_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,128}")
_SIGNATURE = re.compile(r"[A-Za-z0-9+/=_~-]{64,2048}")


class DirectFallback(OSError):
    """直连未取得可接受的业务 JSON；调用方可在同一授权租约内回退官方页面。"""

    REASONS = frozenset(
        {
            "business",
            "challenge",
            "content_type",
            "http_401",
            "http_403",
            "http_rejected",
            "json",
            "signature",
            "state",
            "status",
            "transport",
        }
    )

    def __init__(self, reason: str):
        if reason not in self.REASONS:
            raise ValueError("未定义的抖音直连诊断")
        self.reason = reason
        super().__init__(reason)


def _decimal(value: str) -> bool:
    return value.isascii() and bool(re.fullmatch(r"[1-9][0-9]*", value))


def _cookie_header(state: bytes) -> tuple[str, str]:
    try:
        saved = json.loads(douyin_state(state))
        cookies = saved["cookies"]
    except (KeyError, OSError, TypeError, ValueError, UnicodeError):
        raise DirectFallback("state") from None
    if not isinstance(cookies, list):
        raise DirectFallback("state")
    parts: list[str] = []
    ms_token = ""
    session = False
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        name, value = cookie.get("name"), cookie.get("value")
        if not isinstance(name, str) or _COOKIE_NAME.fullmatch(name) is None:
            # 浏览器状态里偶尔会混入空名称 Cookie。它不能形成合法请求头字段，
            # 跳过该条即可；无关 Cookie 不应让整份有效授权退化为未知状态。
            continue
        if not isinstance(value, str) or any(
            ord(c) <= 32 or ord(c) >= 127 or c == ";" for c in value
        ):
            continue
        parts.append(f"{name}={value}")
        if name == "sessionid" and value:
            session = True
        if name == "msToken":
            ms_token = value
    # 其余 Cookie 只是随行补充。缺少可安全发送的登录 Cookie 时不能把残缺请求
    # 当作有效直连，仍应回退原授权页面。
    if not parts or not session:
        raise DirectFallback("state")
    return "; ".join(parts), ms_token


class DouyinDirect:
    """生成并发送三条已审计的官方只读请求，不执行浏览器或任意脚本。"""

    def __init__(
        self,
        path: Path,
        *,
        signer: Signer = a_bogus_sign,
        send: Sender | None = None,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self.path = path
        self.signer = signer
        self.send = send
        self.sleep = sleep

    async def _send(self, request: Request) -> tuple[dict[str, str], bytes]:
        try:
            if self.send is not None:
                return await self.send(request)
            return await gateway_exchange(request, self.path)
        except DirectFallback:
            raise
        except (OSError, ValueError, TimeoutError):
            raise DirectFallback("transport") from None

    def _signed_url(self, endpoint: str, params: list[tuple[str, str]], user_agent: str) -> str:
        query = urlencode(params)
        try:
            signature = self.signer(query, user_agent)
        except (KeyError, TypeError, ValueError):
            raise DirectFallback("signature") from None
        if not isinstance(signature, str) or _SIGNATURE.fullmatch(signature) is None:
            raise DirectFallback("signature")
        # 与上游实测请求一致，签名原样追加；固定字符集已排除分隔符和控制字符。
        return f"{endpoint}?{query}&a_bogus={signature}"

    async def _call(
        self,
        url: str,
        *,
        state: bytes,
        user_agent: str,
        referer: str,
    ) -> Document:
        cookie, _ = _cookie_header(state)
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9",
            "referer": referer,
            "user-agent": user_agent,
            "cookie": cookie,
        }
        reply, body = await self._send(
            Request(platform="douyin", url=url, headers=headers, direct=True)
        )
        raw_status = reply.get(DIRECT_STATUS_HEADER, "")
        try:
            status = int(raw_status)
        except ValueError:
            raise DirectFallback("status") from None
        if status == 429:
            raise Limited(reply.get("retry-after"))
        if status in (408, 500, 502, 503, 504):
            raise PollTemporary("NETWORK_INTERRUPTED" if status == 408 else "SERVER_ERROR")
        if reply.get(DIRECT_CHALLENGE_HEADER) == "1":
            raise DirectFallback("challenge")
        if status in (401, 403):
            raise DirectFallback("http_" + str(status))
        if status != 200:
            raise DirectFallback("http_rejected")
        mime = reply.get("content-type", "").split(";", 1)[0].strip().lower()
        if mime not in ("application/json", "text/plain"):
            raise DirectFallback("content_type")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError):
            raise DirectFallback("json") from None
        if not isinstance(payload, dict):
            raise DirectFallback("json")
        if verification_required(payload):
            raise DirectFallback("challenge")
        if type(payload.get("status_code")) is not int or payload["status_code"] != 0:
            raise DirectFallback("business")
        return payload

    async def status(self, uid: str, state: bytes) -> Document:
        if not _decimal(uid):
            raise ValueError("无效 UID")
        params = [
            ("user_ids", uid),
            ("aid", "6383"),
            ("distribution_scenes", "254"),
            ("channel", "test"),
        ]
        return await self._call(
            self._signed_url(STATUS_ENDPOINT, params, WEB_USER_AGENT),
            state=state,
            user_agent=WEB_USER_AGENT,
            referer=REFERER,
        )

    async def reflow(self, room_id: str, sec_uid: str, state: bytes) -> Document:
        if not _decimal(room_id) or re.fullmatch(r"[A-Za-z0-9_-]+", sec_uid) is None:
            raise ValueError("无效房间")
        params = [
            ("room_id", room_id),
            ("sec_user_id", sec_uid),
            ("live_id", "1"),
            ("type_id", "0"),
            ("app_id", "1128"),
            ("verifyFp", "verify_hwj52020_7szNlAB7_pxNY_48Vh_ALKF_GA1Uf3yteoOY"),
            ("version_code", "99.99.99"),
        ]
        for attempt in range(2):
            try:
                return await self._call(
                    self._signed_url(REFLOW_ENDPOINT, params, APP_USER_AGENT),
                    state=state,
                    user_agent=APP_USER_AGENT,
                    referer=REFERER,
                )
            except DirectFallback as exc:
                if exc.reason != "business" or attempt:
                    raise
                # 只记录固定类别；查询、Cookie、签名和响应正文均不进入日志。
                logging.getLogger(__name__).warning("抖音直连瞬时业务拒绝 kind=reflow retry=1")
                await self.sleep(REFLOW_RETRY_SECONDS)
        raise AssertionError("reflow retry loop exhausted")

    async def enter(self, web_rid: str, state: bytes) -> Document:
        if not _decimal(web_rid):
            raise ValueError("无效抖音直播间")
        _, ms_token = _cookie_header(state)
        params = [
            ("aid", "6383"),
            ("app_name", "douyin_web"),
            ("live_id", "1"),
            ("device_platform", "web"),
            ("language", "zh-CN"),
            ("browser_language", "zh-CN"),
            ("browser_platform", "Win32"),
            ("browser_name", "Chrome"),
            ("browser_version", "116.0.0.0"),
            ("web_rid", web_rid),
            ("msToken", ms_token),
        ]
        return await self._call(
            self._signed_url(ENTER_ENDPOINT, params, WEB_USER_AGENT),
            state=state,
            user_agent=WEB_USER_AGENT,
            referer=REFERER + web_rid,
        )
