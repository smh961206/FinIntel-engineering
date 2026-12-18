"""授权浏览器的单跳来源和地址策略。解析器由调用方显式提供。"""

import asyncio
import re
import socket
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from finintel.auth.platform_credentials import Platform

type Resolver = Callable[[str], Awaitable[tuple[str, ...]]]
ASSETS = {
    "bilibili": frozenset({"s1.hdslb.com"}),
    "douyin": frozenset(
        {
            "lf-douyin-pc-web.douyinstatic.com",
            "lf6-cdn-tos.douyinstatic.com",
            "lf-cdn-tos.bytescm.com",
            "lf-security.bytegoofy.com",
        }
    ),
}
HOSTS = {
    "bilibili": {
        "passport.bilibili.com",
        "www.bilibili.com",
        "api.bilibili.com",
        "space.bilibili.com",
        "api.live.bilibili.com",
    },
    "douyin": {"www.douyin.com", "live.douyin.com", "webcast.amemv.com"},
}


def challenge_read(platform: Platform, url: str) -> bool:
    """只允许原始 HTTPS 端点，拒绝改写路径、用户信息及片段。"""
    return platform == "douyin" and bool(
        re.fullmatch(r"https://verify\.snssdk\.com/captcha/get(?:\?[^#\\\x00-\x20\x7f]+)?", url)
    )


def avatar_url(platform: Platform, url: str) -> bool:
    """独立的头像白名单，不授权页面或脚本使用这些来源。"""
    if platform == "bilibili":
        return bool(
            re.fullmatch(
                r"https://i[012]\.hdslb\.com/bfs/face/[a-fA-F0-9]{32,64}\.(?:jpg|jpeg|png|webp)",
                url,
            )
        )
    return bool(
        re.fullmatch(
            r"https://p(?:3|9|26)(?:-pc)?\.douyinpic\.com/aweme/(?:100x100|200x200|720x720)"
            r"/[A-Za-z0-9_-]{8,160}(?:\.(?:jpg|jpeg|png|webp))?(?:\?[A-Za-z0-9_%=&+-]{1,1024})?",
            url,
        )
    )


def allowed(platform: Platform, url: str, *, assets: bool = False) -> bool:
    if (
        not url.startswith("https://")
        or "\\" in url
        or any(ord(c) <= 32 or ord(c) == 127 for c in url)
    ):
        return False
    try:
        host = urlsplit(url).netloc
        return host in HOSTS[platform] or (assets and host in ASSETS[platform])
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


async def pin(platform: Platform, url: str, resolve: Resolver) -> Pin:
    if not (
        allowed(platform, url, assets=True)
        or avatar_url(platform, url)
        or challenge_read(platform, url)
    ):
        raise OSError("平台来源不符")
    host = urlsplit(url).netloc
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
    platform: Platform, url: str, resolve: Resolver
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    """仅供单次连接使用。没有 HTTP 自动重定向、代理环境变量或域名重试。"""
    target = await pin(platform, url, resolve)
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
        async with asyncio.timeout(2):
            await writer.wait_closed()
