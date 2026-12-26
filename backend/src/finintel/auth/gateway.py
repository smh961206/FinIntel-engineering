"""仅处理平台登录及只读核验的私有单跳出口。"""

import asyncio
import base64
import json
import logging
import math
import os
import socket
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urljoin, urlsplit
from uuid import UUID

import h11
from pydantic import BaseModel, ConfigDict, Field

from finintel.auth.bili_media import direct_capture, serve_media
from finintel.auth.challenge_images import ImagePermissions, digest, image_candidate
from finintel.auth.douyin_http import read_signed
from finintel.auth.egress import (
    Resolver,
    allowed,
    challenge_read,
    challenge_submit,
    pinned_tls,
    resource_url,
)
from finintel.auth.live_endpoints import (
    BILI_IDENTITY_ENDPOINT,
    BILI_STATUS_ENDPOINTS,
    ENTER_ENDPOINT,
    REFERER,
    REFLOW_ENDPOINT,
    ROOM_ENDPOINT,
    STATUS_ENDPOINT,
)
from finintel.auth.platform_credentials import Platform
from finintel.auth.poll_errors import Limited
from finintel.auth.profile_links import profile_target
from finintel.auth.read_timeouts import (
    DIRECT_EXCHANGE_TIMEOUT,
    DIRECT_GATEWAY_TIMEOUT,
    EXCHANGE_TIMEOUT,
    GATEWAY_TIMEOUT,
)
from finintel.auth.scan_network import serve_scan
from finintel.auth.verification_followup import (
    CREDENTIAL_HEADERS,
    CSRF_HEADER,
    FORM,
    HOME_SCRIPT,
    ORIGIN,
    PAGE_SCRIPTS,
    followup,
)

SOCKET = Path("/run/finintel-auth/egress.sock")
LIMIT = 6 * 1024 * 1024
_AUTH_READS = {
    "passport.bilibili.com": {
        "/login",
        "/x/passport-login/web/qrcode/generate",
        "/x/passport-login/web/qrcode/poll",
    },
    "api.bilibili.com": {"/x/web-interface/nav"},
    "www.douyin.com": {
        "/",
        "/aweme/v1/web/user/profile/self/",
        "/passport/web/get_qrcode/",
        "/passport/web/check_qrconnect/",
    },
}
READS = {
    **_AUTH_READS,
    "api.bilibili.com": _AUTH_READS["api.bilibili.com"]
    | {"/x/space/wbi/acc/info", "/x/frontend/finger/spi"},
    "www.douyin.com": _AUTH_READS["www.douyin.com"] | {"/aweme/v1/web/user/profile/other/"},
}
_LIVE_READS = frozenset({ROOM_ENDPOINT, STATUS_ENDPOINT, REFLOW_ENDPOINT})
DIRECT_READS = {
    STATUS_ENDPOINT: frozenset({"user_ids", "aid", "distribution_scenes", "channel", "a_bogus"}),
    ENTER_ENDPOINT: frozenset(
        {
            "aid",
            "app_name",
            "live_id",
            "device_platform",
            "language",
            "browser_language",
            "browser_platform",
            "browser_name",
            "browser_version",
            "web_rid",
            "msToken",
            "a_bogus",
        }
    ),
    REFLOW_ENDPOINT: frozenset(
        {
            "room_id",
            "sec_user_id",
            "live_id",
            "type_id",
            "app_id",
            "verifyFp",
            "version_code",
            "a_bogus",
        }
    ),
}
DIRECT_STATUS_HEADER = "x-finintel-status"
DIRECT_CHALLENGE_HEADER = "x-finintel-challenge"
RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "access-control-allow-origin",
        "access-control-allow-credentials",
        "content-security-policy",
        "x-content-type-options",
        "cross-origin-resource-policy",
        "referrer-policy",
        "retry-after",
        "set-cookie",
    }
)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    platform: Platform
    submission: str | None = Field(default=None, min_length=4, max_length=21848, repr=False)
    scope: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$", repr=False)
    url: str = Field(max_length=8192, repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    resource: Literal["asset", "avatar", "share"] | None = None
    direct: bool = Field(default=False, strict=True, repr=False)


def permitted(platform: Platform, url: str) -> bool:
    if not allowed(platform, url):
        return False
    parsed = urlsplit(url)
    host, path = parsed.netloc, parsed.path
    if parsed.fragment or "%" in path or "//" in path or ".." in path:
        return False
    if url.partition("?")[0] in _LIVE_READS:
        return True
    if path in READS.get(host, set()):
        return True
    if host == "space.bilibili.com":
        return path[1:].isascii() and path[1:].isdigit()
    if host == "www.douyin.com" and path.startswith("/user/"):
        uid = path[6:]
        return uid.isascii() and uid.replace("-", "").replace("_", "").isalnum()
    return False


def direct_permitted(url: str) -> bool:
    """抖音受控直连只允许固定官方只读路径、固定参数集合和唯一签名。"""
    if not allowed("douyin", url):
        return False
    parsed = urlsplit(url)
    expected = DIRECT_READS.get(url.partition("?")[0])
    if (
        expected is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or "%" in parsed.path
        or "//" in parsed.path
        or ".." in parsed.path
        or not parsed.query
    ):
        return False
    parts = parsed.query.split("&")
    if len(parts) != len(expected):
        return False
    keys: list[str] = []
    signature = ""
    for part in parts:
        key, separator, value = part.partition("=")
        if not separator or not key or any(ord(c) <= 32 or ord(c) >= 127 for c in part):
            return False
        keys.append(key)
        if key == "a_bogus":
            signature = value
        elif not value and not (parsed.path == "/webcast/room/web/enter/" and key == "msToken"):
            # 只有身份签名请求的 msToken 按上游约定允许为空。
            return False
    return (
        len(set(keys)) == len(keys)
        and set(keys) == expected
        and 64 <= len(signature) <= 2048
        and all(32 < ord(c) < 127 for c in signature)
    )


def direct_referer(url: str, value: str) -> bool:
    parsed = urlsplit(url)
    if url.partition("?")[0] == ENTER_ENDPOINT:
        params = dict(parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=32))
        web_rid = params.get("web_rid", "")
        return bool(web_rid) and value == REFERER + web_rid
    return value == REFERER


def signed_headers(req: Request) -> dict[str, str]:
    if (
        not req.direct
        or req.platform != "douyin"
        or req.submission is not None
        or req.scope is not None
        or not direct_permitted(req.url)
        or req.headers.get("origin")
    ):
        raise ValueError
    url = urlsplit(req.url)
    headers = {"host": url.netloc, "accept-encoding": "identity"}
    for key in ("accept", "user-agent", "accept-language", "referer", "cookie"):
        if value := req.headers.get(key):
            headers[key] = value
    if not headers.get("user-agent") or not direct_referer(req.url, headers.get("referer", "")):
        raise ValueError
    # 复用既有 HTTP 请求头字符及格式校验，HTTP/2 不发送 hop-by-hop 的 Connection。
    h11.Request(method="GET", target=url.path + "?" + url.query, headers=list(headers.items()))
    return headers


async def fetch_signed(req: Request, resolver: Resolver) -> tuple[dict[str, str], bytes]:
    status, raw_headers, body = await read_signed(req.url, signed_headers(req), resolver, LIMIT)
    headers: dict[str, str] = {DIRECT_STATUS_HEADER: str(status)}
    for key, value in raw_headers:
        name = key.decode("ascii").lower()
        if name == "content-encoding" and value != b"identity":
            raise OSError("不支持该响应编码")
        if name == "x-vc-bdturing-parameters":
            headers[DIRECT_CHALLENGE_HEADER] = "1"
            continue
        if name == "set-cookie" or name not in RESPONSE_HEADERS:
            continue
        if name in headers:
            raise OSError("响应头重复")
        headers[name] = value.decode("latin1")
    return headers, body


async def resolve(host: str) -> tuple[str, ...]:
    results = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return tuple(dict.fromkeys(str(item[4][0]) for item in results))


def request_bytes(req: Request, connection: h11.Connection, *, image: bool = False) -> bytes:
    if req.resource and (
        req.direct
        or req.scope
        or req.submission
        or image
        or not resource_url(req.url)
        or (req.resource == "asset" and req.platform != "bilibili")
        or (req.resource == "share" and profile_target(req.platform, req.url) is not None)
    ):
        raise ValueError
    direct = req.direct
    if direct and (
        req.platform != "douyin"
        or req.submission is not None
        or req.scope is not None
        or not direct_permitted(req.url)
    ):
        raise ValueError
    anonymous = req.resource is not None
    submit = challenge_submit(req.platform, req.url)
    extra = followup(req.platform, req.url)
    challenge = submit or challenge_read(req.platform, req.url) or extra is not None
    if extra == FORM and any(name.lower() in CREDENTIAL_HEADERS for name in req.headers):
        raise ValueError
    if (submit or extra == FORM) != (req.submission is not None):
        raise ValueError
    if image and (not req.scope or not image_candidate(req.platform, req.url)):
        raise ValueError
    default_origin = ORIGIN if extra in PAGE_SCRIPTS else ""
    if challenge and (not req.scope or req.headers.get("origin", default_origin) != ORIGIN):
        raise ValueError
    if (
        not image
        and not anonymous
        and not challenge
        and not permitted(req.platform, req.url)
        and not (direct and direct_permitted(req.url))
    ):
        raise ValueError
    url = urlsplit(req.url)
    if direct:
        headers = {**signed_headers(req), "connection": "close"}
        data = connection.send(
            h11.Request(
                method="GET", target=url.path + "?" + url.query, headers=list(headers.items())
            )
        )
        connection.send(h11.EndOfMessage())
        if not data:
            raise ValueError
        return data
    headers = {"host": url.netloc, "connection": "close", "accept-encoding": "identity"}
    for key in ("accept", "user-agent", "accept-language", "origin", "referer", "cookie"):
        if anonymous or image:
            break
        value = req.headers.get(key)
        if not value or (key == "cookie" and challenge):
            continue
        if key in {"origin", "referer"}:
            if not allowed(req.platform, value):
                continue
            value = "https://" + urlsplit(value).netloc + ("/" if key == "referer" else "")
        headers[key] = value
    target = (url.path or "/") + ("?" + url.query if url.query else "")
    payload = b""
    if req.submission:
        payload = base64.b64decode(req.submission, validate=True)
        mime = req.headers.get("content-type", "")
        if len(payload) > 16384 or mime.lower().split(";")[0] not in {
            "application/json",
            "text/plain",
            "application/x-www-form-urlencoded",
        }:
            raise ValueError
        if extra == FORM:
            if mime.lower().split(";")[0].strip() != "application/x-www-form-urlencoded":
                raise ValueError
            csrf = req.headers.get(CSRF_HEADER)
            if csrf is None or len(csrf) > 1024 or (csrf and not csrf.isprintable()):
                raise ValueError
            headers[CSRF_HEADER] = csrf
        headers["content-type"] = mime
        headers["content-length"] = str(len(payload))
    data = connection.send(
        h11.Request(
            method="POST" if req.submission else "GET", target=target, headers=list(headers.items())
        )
    )
    if payload:
        data += connection.send(h11.Data(data=payload))
    connection.send(h11.EndOfMessage())
    if not data:
        raise ValueError
    return data


async def check_form_origin(req: Request, resolver: Resolver) -> None:
    """浏览器拦截层只交付 POST，先向原站核实相同路径的跨域许可。"""
    if followup(req.platform, req.url) != FORM:
        raise ValueError
    url = urlsplit(req.url)
    target = (url.path or "/") + ("?" + url.query if url.query else "")
    conn = h11.Connection(h11.CLIENT, max_incomplete_event_size=32768)
    request = h11.Request(
        method="OPTIONS",
        target=target,
        headers=[
            ("host", url.netloc),
            ("origin", ORIGIN),
            ("connection", "close"),
            ("access-control-request-method", "POST"),
            ("access-control-request-headers", CSRF_HEADER),
        ],
    )
    async with pinned_tls(req.platform, req.url, resolver) as (reader, writer):
        writer.write(conn.send(request) + conn.send(h11.EndOfMessage()))
        await writer.drain()
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                conn.receive_data(await reader.read(32768))
                continue
            if isinstance(event, h11.InformationalResponse) and event.status_code != 101:
                continue
            if not isinstance(event, h11.Response):
                logging.getLogger(__name__).warning("douyin_exchange preflight=invalid_response")
                raise OSError("未取得跨域许可")
            logging.getLogger(__name__).warning(
                "douyin_exchange preflight=http_%d", event.status_code
            )
            if not 200 <= event.status_code < 300:
                raise OSError("未取得跨域许可")
            origins = [v for k, v in event.headers if k == b"access-control-allow-origin"]
            names = {
                item.strip().lower()
                for k, v in event.headers
                if k == b"access-control-allow-headers"
                for item in v.split(b",")
            }
            # 仅用于固定的无凭据表单。保留响应原值，由 Chromium 再做 CORS 检查。
            if origins not in ([ORIGIN.encode()], [b"*"]):
                kind = "missing" if not origins else "mismatch"
                logging.getLogger(__name__).warning("douyin_exchange preflight=origin_%s", kind)
                raise OSError("跨域来源不符")
            if CSRF_HEADER.encode() not in names and b"*" not in names:
                kind = "missing" if not names else "mismatch"
                logging.getLogger(__name__).warning("douyin_exchange preflight=header_%s", kind)
                raise OSError("跨域请求头不符")
            return


async def fetch(
    req: Request, resolver: Resolver, images: ImagePermissions | None = None
) -> tuple[dict[str, str], bytes]:
    if req.resource is None:
        return await _fetch_once(req, resolver, images)
    seen: set[str] = set()
    for _ in range(5):
        if req.url in seen:
            raise OSError("资源跳转循环")
        seen.add(req.url)
        try:
            return await _fetch_once(req, resolver, None)
        except _ResourceRedirect as redirect:
            target = urljoin(req.url, redirect.location).split("#", 1)[0]
            if req.resource == "share" and profile_target(req.platform, target) is not None:
                return {}, target.split("?", 1)[0].encode("ascii")
            req = Request(platform=req.platform, url=target, resource=req.resource)
    raise OSError("资源跳转超限")


class _ResourceRedirect(Exception):
    def __init__(self, location: str) -> None:
        super().__init__("匿名资源跳转")
        self.location = location


async def _fetch_once(
    req: Request, resolver: Resolver, images: ImagePermissions | None
) -> tuple[dict[str, str], bytes]:
    if req.direct:
        if req.resource:
            raise ValueError
        return await fetch_signed(req, resolver)
    conn = h11.Connection(h11.CLIENT, max_incomplete_event_size=32768)
    image = bool(req.scope and image_candidate(req.platform, req.url))
    if image and (not images or not req.scope or not images.take(req.scope, req.url)):
        raise ValueError
    try:
        raw = request_bytes(req, conn, image=image)
    except (ValueError, h11.ProtocolError):
        if req.submission:
            logging.getLogger(__name__).warning("douyin_exchange rejected=request_format")
        raise
    anonymous = req.resource is not None
    submit = challenge_submit(req.platform, req.url)
    extra = followup(req.platform, req.url)
    challenge = submit or challenge_read(req.platform, req.url) or extra is not None
    grant = None
    if extra:
        permission = digest(req.url).hex() if extra == HOME_SCRIPT else extra
        if images and req.scope:
            grant = images.take_followup(req.scope, permission, url=req.url)
        if not grant:
            logging.getLogger(__name__).warning("douyin_exchange rejected=followup_grant")
            raise ValueError
        if extra == FORM:
            try:
                await check_form_origin(req, resolver)
            except (OSError, h11.ProtocolError, asyncio.CancelledError) as exc:
                logging.getLogger(__name__).warning(
                    "douyin_exchange rejected=preflight failure=%s", type(exc).__name__
                )
                raise
            logging.getLogger(__name__).warning("douyin_exchange stage=preflight_accepted")
    if submit and (not images or not req.scope or not images.consume_delivery(req.scope)):
        logging.getLogger(__name__).warning("douyin_exchange rejected=image_grant")
        raise ValueError
    headers: dict[str, str] = {}
    body = bytearray()
    async with pinned_tls(req.platform, req.url, resolver, image=image, anonymous=anonymous) as (
        reader,
        writer,
    ):
        writer.write(raw)
        await writer.drain()
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                conn.receive_data(await reader.read(65536))
            elif isinstance(event, h11.Response):
                if anonymous and event.status_code in {301, 302, 303, 307, 308}:
                    destinations = [v for k, v in event.headers if k == b"location"]
                    if len(destinations) != 1 or not destinations[0]:
                        raise OSError("资源跳转无效")
                    raise _ResourceRedirect(destinations[0].decode("ascii"))
                if req.resource == "share":
                    raise OSError("分享短链未返回主页跳转")
                if (
                    not anonymous
                    and req.platform == "bilibili"
                    and req.url.partition("?")[0] in BILI_STATUS_ENDPOINTS
                    and event.status_code in (401, 403, 412, 429)
                ):
                    # 仅传递明确的拒绝类别和冷却秒数。错误正文、票据和原始头不出网关。
                    headers[DIRECT_STATUS_HEADER] = str(event.status_code)
                    if event.status_code in (412, 429):
                        for key, value in event.headers:
                            if key == b"retry-after":
                                delay = Limited(value.decode("ascii", errors="replace")).delay
                                if delay and delay > 0:
                                    headers["retry-after"] = str(math.ceil(delay))
                                break
                    return headers, b""
                if event.status_code != 200:
                    if submit or extra:
                        logging.getLogger(__name__).warning(
                            "douyin_exchange rejected=http_%d", event.status_code
                        )
                    raise OSError("平台未返回成功响应")
                for key, value in event.headers:
                    name = key.decode("ascii")
                    if name == "content-encoding" and value != b"identity":
                        if submit:
                            logging.getLogger(__name__).warning("douyin_exchange rejected=encoding")
                        raise OSError("不支持该响应编码")
                    if image and name not in {"content-type", "access-control-allow-origin"}:
                        continue
                    if req.resource == "avatar" and name != "content-type":
                        continue
                    if name not in RESPONSE_HEADERS:
                        continue
                    if name == "set-cookie" and submit:
                        logging.getLogger(__name__).warning("douyin_exchange stage=cookie_filtered")
                    if name == "set-cookie" and (challenge or anonymous):
                        continue
                    if name in headers and name != "set-cookie":
                        if submit:
                            logging.getLogger(__name__).warning(
                                "douyin_exchange rejected=duplicate_header"
                            )
                        raise OSError("响应头重复")
                    headers[name] = (
                        headers[name] + "\n" if name in headers else ""
                    ) + value.decode("latin1")
            elif isinstance(event, h11.Data):
                if len(body) + len(event.data) > (
                    2 * 1024 * 1024 if req.resource == "avatar" or image else LIMIT
                ):
                    raise OSError("响应过大")
                body.extend(event.data)
            elif isinstance(event, h11.EndOfMessage):
                if image:
                    if headers.get("content-type", "").split(";")[0].strip().lower() not in {
                        "image/jpeg",
                        "image/png",
                        "image/webp",
                        "image/avif",
                    }:
                        raise OSError("图片类型不符")
                    headers["x-content-type-options"] = "nosniff"
                if image and images and req.scope:
                    images.mark_delivery(req.scope)
                if extra:
                    if (extra not in PAGE_SCRIPTS or "origin" in req.headers) and headers.get(
                        "access-control-allow-origin"
                    ) not in {ORIGIN, "*"}:
                        logging.getLogger(__name__).warning(
                            "douyin_exchange rejected=followup_origin"
                        )
                        raise OSError("跨域响应不符")
                    if extra != FORM and headers.get("content-type", "").split(";")[
                        0
                    ].strip().lower() not in {
                        "application/javascript",
                        "text/javascript",
                        "application/x-javascript",
                    }:
                        raise OSError("脚本类型不符")
                    if (
                        not images
                        or not req.scope
                        or not grant
                        or not images.is_current(req.scope, grant)
                    ):
                        raise OSError("验证会话已更新或过期")
                    if extra == FORM:
                        linked = images.grant_home_script(req.scope, bytes(body))
                        logging.getLogger(__name__).warning(
                            "douyin_exchange home_reference=%d", linked
                        )
                    elif extra == HOME_SCRIPT:
                        grant.passport_files = set()
                if submit and images and req.scope:
                    images.finish_submission(req.scope, bytes(body))
                if challenge_read(req.platform, req.url) and images and req.scope:
                    images.replace(req.scope, bytes(body))
                return headers, bytes(body)
            else:
                raise OSError("响应协议不符")


def _priority_read(req: Request) -> bool:
    """只按既有端点分配容量。实际访问仍由 fetch 核验来源、凭据及一次性授权。"""
    if req.resource is not None:
        return False
    if req.direct:
        return (
            req.platform == "douyin"
            and req.scope is None
            and req.submission is None
            and direct_permitted(req.url)
        )
    if req.scope is not None:
        return (
            challenge_read(req.platform, req.url)
            or challenge_submit(req.platform, req.url)
            or image_candidate(req.platform, req.url)
            or followup(req.platform, req.url) is not None
        )
    if req.submission is not None or not permitted(req.platform, req.url):
        return False
    parsed = urlsplit(req.url)
    return (
        parsed.path in _AUTH_READS.get(parsed.netloc, set())
        or req.url.partition("?")[0] in _LIVE_READS
    )


class _GatewayCapacity:
    def __init__(self) -> None:
        self._total = asyncio.Semaphore(12)
        self._background = asyncio.Semaphore(8)

    @asynccontextmanager
    async def slot(self, req: Request) -> AsyncIterator[None]:
        # 资料页和匿名资源先等自己的名额，不能边排队边占用授权和直播所需的总名额。
        # 排队、读取和交付共用原时限。取消或异常时按相反顺序归还已取得的名额。
        timeout = DIRECT_GATEWAY_TIMEOUT if req.direct else GATEWAY_TIMEOUT
        async with asyncio.timeout(timeout):
            background = nullcontext() if _priority_read(req) else self._background
            async with background, self._total:
                yield


def _cancel_on_disconnect(req: Request) -> bool:
    # 扫码、验证和一次性提交仍按原时限处理，不能根据断开推定操作未发生。
    if req.scope or req.submission:
        return False
    parsed = urlsplit(req.url)
    if parsed.path not in _AUTH_READS.get(parsed.netloc, set()):
        return True
    return req.url.partition("?")[0] in {
        BILI_IDENTITY_ENDPOINT,
        "https://www.douyin.com/aweme/v1/web/user/profile/self/",
    }


async def serve(path: Path = SOCKET, resolver: Resolver = resolve) -> asyncio.Server:
    capacity = _GatewayCapacity()
    images = ImagePermissions()

    async def transfer(
        req: Request,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        cancellable: bool,
    ) -> None:
        async with capacity.slot(req):
            if cancellable and reader.at_eof():
                return
            try:
                headers, body = await fetch(req, resolver, images)
            except (ValueError, OSError, h11.ProtocolError, asyncio.CancelledError) as exc:
                if req.submission:
                    logging.getLogger(__name__).warning(
                        "douyin_exchange failed=%s", type(exc).__name__
                    )
                raise
            writer.write(json.dumps([headers, len(body)]).encode() + b"\n" + body)
            if req.submission:
                logging.getLogger(__name__).warning("douyin_exchange stage=response_complete")
            await writer.drain()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(3):
                line = await reader.readline()
            if line == b"ready\n":
                writer.write(b"ready\n")
                await writer.drain()
            else:
                req = Request.model_validate_json(line)
                # 一条连接只承载一次读取，exchange 等回复期间保持写端打开。
                # 断开时一并撤销排队或在途读取。扫码、验证和一次性提交沿用原流程。
                if not _cancel_on_disconnect(req):
                    await transfer(req, reader, writer, cancellable=False)
                    return
                operation = asyncio.create_task(transfer(req, reader, writer, cancellable=True))
                disconnected = asyncio.create_task(reader.read(1))
                try:
                    await asyncio.wait(
                        (operation, disconnected), return_when=asyncio.FIRST_COMPLETED
                    )
                    if operation.done():
                        operation.result()
                finally:
                    operation.cancel()
                    disconnected.cancel()
                    await asyncio.gather(operation, disconnected, return_exceptions=True)
        except (ValueError, OSError, h11.ProtocolError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_unix_server(handle, path=path, limit=32768, start_serving=False)
    await asyncio.to_thread(path.chmod, 0o600)
    await server.start_serving()
    return server


async def exchange(req: Request, path: Path = SOCKET) -> tuple[dict[str, str], bytes]:
    async with asyncio.timeout(DIRECT_EXCHANGE_TIMEOUT if req.direct else EXCHANGE_TIMEOUT):
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            line = req.model_dump_json().encode() + b"\n"
            if len(line) > 32768:
                raise OSError("出口请求过大")
            writer.write(line)
            await writer.drain()
            try:
                line = await reader.readline()
                if not line.endswith(b"\n"):
                    raise ValueError
                envelope = json.loads(line)
                if not isinstance(envelope, list) or len(envelope) != 2:
                    raise ValueError
                headers, size = envelope
                if (
                    not isinstance(headers, dict)
                    or not all(isinstance(value, str) for value in headers.values())
                    or type(size) is not int
                    or not 0 <= size <= LIMIT
                ):
                    raise ValueError
                return headers, await reader.readexactly(size)
            except (ValueError, RecursionError, asyncio.IncompleteReadError):
                raise OSError("出口响应无效或不完整") from None
        finally:
            writer.close()


async def main() -> None:
    if os.getuid() != 10001 or SOCKET.parent.stat().st_mode & 0o077:
        raise RuntimeError("出口目录权限不符")
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(await serve_scan(SOCKET.with_name("scan.sock"), resolve))
        if os.getenv("FININTEL_MODE") == "auto_record":
            if os.getenv("BILI_TRIAL_SESSION"):
                raise RuntimeError("禁止混用单场录制")
            for platform in ("bilibili", "douyin"):
                await stack.enter_async_context(
                    await serve_media(
                        SOCKET.with_name(platform + ".sock"),
                        resolve,
                        None,
                        continuous=True,
                        platform=platform,
                    )
                )
        elif scope := os.getenv("BILI_TRIAL_SESSION"):
            await stack.enter_async_context(
                await serve_media(
                    SOCKET.with_name("bili.sock"),
                    resolve,
                    UUID(scope),
                    continuous=direct_capture(UUID(scope), os.environ)
                    or bool(os.getenv("BILI_CONTINUE_FROM")),
                )
            )
        server = await stack.enter_async_context(await serve())
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
