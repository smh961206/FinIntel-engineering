"""受限 HLS 清单/分片出口。响应完整后才向 Collector 交付有界字节。"""

import asyncio
import re
import socket
import ssl
from contextlib import suppress
from ipaddress import ip_address
from urllib.parse import urljoin, urlsplit

import h11

from finintel.auth.egress import Resolver, public
from finintel.auth.platform_credentials import Platform
from finintel.collection.rooms import decimal_id

PLAYLIST_LIMIT = 1024**2
SEGMENT_LIMIT = 64 * 1024**2
_SUFFIXES = (".m3u8", ".ts", ".m4s", ".mp4")


def hls_host(url: str, platform: Platform) -> str:
    """官方响应中的 HLS 地址与 FLV 共享公网上游安全边界。"""
    from .bili_media import media_host

    if len(url) > 8192 or not re.fullmatch(r"https://[!-~]+", url) or any(c in url for c in "#\\"):
        raise ValueError("HLS 地址非法")
    parts = urlsplit(url)
    if not parts.path.endswith(_SUFFIXES):
        raise ValueError("HLS 资源类型非法")
    # 复用已审核的主机及路径约束；不同媒体扩展名及无查询串的分片是允许的。
    suffix = next(s for s in _SUFFIXES if parts.path.endswith(s))
    surrogate = f"https://{parts.netloc}{parts.path[: -len(suffix)]}.flv?{parts.query or 'hls=1'}"
    return media_host(surrogate, platform, trusted_cdn=True)


def hls_reference(base: str, reference: str, platform: Platform) -> str:
    """只接受清单中同源或平台已知 CDN 的完整 HTTPS 资源。"""
    if (
        not reference
        or "\\" in reference
        or "#" in reference
        or any(c.isspace() for c in reference)
    ):
        raise ValueError("HLS 引用非法")
    if any(part in (".", "..") for part in urlsplit(reference).path.split("/")):
        raise ValueError("HLS 路径穿越")
    target = urljoin(base, reference)
    host = hls_host(target, platform)
    permitted = (
        (".bilivideo.com", ".bilivideo.cn", ".bilibili.com")
        if platform == "bilibili"
        else (".douyincdn.com", ".douyinliving.com")
    )
    if host.lower() != hls_host(base, platform).lower() and not host.lower().endswith(permitted):
        raise ValueError("HLS 跨来源引用被拒绝")
    return target


async def _fetch_once(
    url: str, resolve: Resolver, room: str, platform: Platform
) -> tuple[int, bytes, str | None]:
    host = hls_host(url, platform)
    parts = urlsplit(url)
    origin = "https://live.bilibili.com" if platform == "bilibili" else "https://live.douyin.com"
    limit = PLAYLIST_LIMIT if parts.path.endswith(".m3u8") else SEGMENT_LIMIT
    async with asyncio.timeout(8):
        addresses = await resolve(host)
        if not addresses or not all(public(ip) for ip in addresses):
            raise ValueError("HLS 非公网出口")
        ip = str(ip_address(addresses[0]))
        reader, writer = await asyncio.open_connection(
            ip,
            443,
            flags=socket.AI_NUMERICHOST,
            ssl=ssl.create_default_context(),
            server_hostname=host,
        )
    try:
        peer = writer.get_extra_info("peername")
        if not peer or peer[1] != 443 or ip_address(peer[0]) != ip_address(ip):
            raise ValueError("HLS 出口地址变化")
        conn = h11.Connection(h11.CLIENT)
        writer.write(
            conn.send(
                h11.Request(
                    method="GET",
                    target=(parts.path + ("?" + parts.query if parts.query else "")).encode(),
                    headers=[
                        ("Host", host),
                        ("Referer", origin + "/" + room),
                        ("Origin", origin),
                        ("User-Agent", "FinIntel-Collector/1.0"),
                        ("Accept", "*/*"),
                        ("Accept-Encoding", "identity"),
                        ("Connection", "close"),
                    ],
                )
            )
            or b""
        )
        writer.write(conn.send(h11.EndOfMessage()) or b"")
        await writer.drain()
        body = bytearray()
        async with asyncio.timeout(25):
            while True:
                event = conn.next_event()
                if event is h11.NEED_DATA:
                    chunk = await reader.read(65536)
                    conn.receive_data(chunk)
                elif isinstance(event, h11.Response):
                    if event.status_code in (301, 302, 303, 307, 308):
                        locations = [v for k, v in event.headers if k == b"location"]
                        if len(locations) != 1:
                            raise ValueError("HLS 跳转无效")
                        return event.status_code, b"", locations[0].decode("ascii")
                    if event.status_code != 200:
                        return event.status_code, b"", None
                    if any(k == b"content-encoding" and v != b"identity" for k, v in event.headers):
                        raise ValueError("HLS 压缩响应不受支持")
                elif isinstance(event, h11.Data):
                    body.extend(event.data)
                    if len(body) > limit:
                        raise ValueError("HLS 响应超过容量")
                elif isinstance(event, h11.EndOfMessage):
                    if not body:
                        raise ConnectionError("HLS 响应无内容")
                    return 200, bytes(body), None
                else:
                    raise ConnectionError("HLS 响应截断")
    finally:
        writer.close()
        with suppress(OSError, TimeoutError):
            async with asyncio.timeout(2):
                await writer.wait_closed()


async def fetch_hls(
    url: str, resolve: Resolver, room: str, platform: Platform
) -> tuple[int, str, bytes]:
    if not decimal_id(room) or len(room) > 32:
        raise ValueError("标准房间号无效")
    seen = {url}
    for _ in range(5):
        status, body, location = await _fetch_once(url, resolve, room, platform)
        if location is None:
            return status, url, body
        target = hls_reference(url, location, platform)
        if target in seen:
            raise ValueError("HLS 跳转循环")
        seen.add(target)
        url = target
    raise ValueError("HLS 跳转超限")
