"""授权浏览器的单跳来源和地址策略。解析器由调用方显式提供。"""

import asyncio
import logging
import re
import socket
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from finintel.auth.challenge_images import image_candidate
from finintel.auth.live_endpoints import BILI_LIVE, DOUYIN_LIVE, DOUYIN_REFLOW
from finintel.auth.platform_credentials import Platform
from finintel.auth.verification_followup import followup

type Resolver = Callable[[str], Awaitable[tuple[str, ...]]]
# 仅供登录态隔离及业务入口核验。匿名资源不查此表。
HOSTS = {
    "bilibili": {
        "passport.bilibili.com",
        "www.bilibili.com",
        "api.bilibili.com",
        "space.bilibili.com",
        BILI_LIVE,
    },
    "douyin": {"www.douyin.com", DOUYIN_LIVE, DOUYIN_REFLOW},
}


def challenge_read(platform: Platform, url: str) -> bool:
    """只允许原始 HTTPS 端点，拒绝改写路径、用户信息及片段。"""
    return platform == "douyin" and bool(
        re.fullmatch(r"https://verify\.snssdk\.com/captcha/get(?:\?[^#\\\x00-\x20\x7f]+)?", url)
    )


def challenge_submit(platform: Platform, url: str) -> bool:
    return platform == "douyin" and bool(
        re.fullmatch(r"https://verify\.snssdk\.com/captcha/verify(?:\?[^#\\\x00-\x20\x7f]+)?", url)
    )


def resource_url(url: str) -> bool:
    """平台引用的匿名资源。域名可轮换，目标仍须逐跳通过公网与 TLS 校验。"""
    if not re.fullmatch(r"https://[!-~]{1,8184}", url) or "\\" in url or "#" in url:
        return False
    try:
        host = urlsplit(url).netloc
    except ValueError:
        return False
    return public_hostname(host.removesuffix(":443"))


def public_hostname(host: str) -> bool:
    name = host.lower().removesuffix(".")
    if (
        "." not in name
        or not name.isascii()
        or not name.isprintable()
        or any(c in name for c in " @[]:%/?#\\")
        or name.endswith((".localhost", ".local", ".internal", ".home.arpa"))
    ):
        return False
    try:
        ip_address(name)
    except ValueError:
        return True
    return False


def allowed(platform: Platform, url: str) -> bool:
    if (
        not url.startswith("https://")
        or "\\" in url
        or any(ord(c) <= 32 or ord(c) == 127 for c in url)
    ):
        return False
    try:
        host = urlsplit(url).netloc
        return host in HOSTS[platform]
    except ValueError:
        return False


@dataclass(frozen=True)
class Pin:
    host: str
    address: str


def public(value: str) -> bool:
    address = ip_address(value)
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, IPv6Address):
        return (
            address.scope_id is None
            and address.ipv4_mapped is None
            and address.sixtofour is None
            and address.teredo is None
            and not address.is_site_local
        )
    return True


async def pin(
    platform: Platform, url: str, resolve: Resolver, *, image: bool = False, anonymous: bool = False
) -> Pin:
    if anonymous:
        if not resource_url(url):
            raise OSError("资源地址无效")
    elif not (
        allowed(platform, url)
        or challenge_read(platform, url)
        or challenge_submit(platform, url)
        or followup(platform, url) is not None
        or (image and image_candidate(platform, url))
    ):
        raise OSError("平台来源不符")
    host = urlsplit(url).netloc.removesuffix(":443")
    try:
        async with asyncio.timeout(3):
            answers = await resolve(host)
        if answers and all(public(value) for value in answers):
            return Pin(host, str(ip_address(answers[0])))
    except (OSError, ValueError):
        pass
    raise OSError("平台地址不可用")


@asynccontextmanager
async def pinned_tls(
    platform: Platform, url: str, resolve: Resolver, *, image: bool = False, anonymous: bool = False
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    """仅供单次连接使用。没有 HTTP 自动重定向、代理环境变量或域名重试。"""
    target = await pin(platform, url, resolve, image=image, anonymous=anonymous)
    context = ssl.create_default_context()
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_connection(
            target.address,
            443,
            flags=socket.AI_NUMERICHOST,
            ssl=context,
            server_hostname=target.host,
        )
    try:
        peer = writer.get_extra_info("peername")
        if not peer or peer[1] != 443 or ip_address(peer[0]) != ip_address(target.address):
            raise OSError("平台连接地址不符")
        yield reader, writer
    finally:
        writer.close()
        try:
            async with asyncio.timeout(2):
                await writer.wait_closed()
        except OSError:
            # 原生验证只发一次。收尾异常不能覆盖完整响应或原有读取错误。
            if not (challenge_submit(platform, url) or followup(platform, url)):
                raise
            logging.getLogger(__name__).warning("douyin_exchange cleanup=tls_close")
