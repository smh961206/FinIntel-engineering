"""受限 HLS 清单/分片出口。响应完整后才向 Collector 交付有界字节。"""

import asyncio
import re
from urllib.parse import urljoin, urlsplit

import h11

from finintel.auth.bili_media import connect_media_tls, media_headers
from finintel.auth.egress import Resolver
from finintel.auth.platform_credentials import Platform
from finintel.collection.rooms import decimal_id

PLAYLIST_LIMIT = 1024**2
SEGMENT_LIMIT = 64 * 1024**2
SEGMENT_FIRST_BYTE_SECONDS = 5.0
_SUFFIXES = (".m3u8", ".ts", ".m4s", ".mp4")


class SegmentFirstByteTimeout(TimeoutError):
    """稳定短分片的第一次尝试尚未读到有效正文。"""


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
    """跨域分片与跳转按目标逐跳核验，不依赖 CDN 名单。"""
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
    hls_host(base, platform)
    hls_host(target, platform)
    return target


async def _fetch_once(
    url: str,
    resolve: Resolver,
    room: str,
    platform: Platform,
    first_byte: asyncio.Timeout | None = None,
) -> tuple[int, bytes, str | None]:
    host = hls_host(url, platform)
    parts = urlsplit(url)
    limit = PLAYLIST_LIMIT if parts.path.endswith(".m3u8") else SEGMENT_LIMIT
    reader, writer = await connect_media_tls(host, resolve)
    try:
        conn = h11.Connection(h11.CLIENT)
        writer.write(
            conn.send(
                h11.Request(
                    method="GET",
                    target=(parts.path + ("?" + parts.query if parts.query else "")).encode(),
                    headers=[*media_headers(host, room, platform), ("Accept-Encoding", "identity")],
                )
            )
            or b""
        )
        writer.write(conn.send(h11.EndOfMessage()) or b"")
        await writer.drain()
        body = bytearray()
        # Collector 的完整分片预算最多 30 秒，IPC 总限时 35 秒。
        # 避免出口先于 Collector 放弃仍在交付的分片。
        async with asyncio.timeout(32):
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
                    if first_byte is not None and not body and event.data:
                        # 响应头和跳转不算媒体。已有真实正文时保护慢下载，仍受
                        # Collector 从上个完整分片起算的总期限与出口容量上限约束。
                        first_byte.reschedule(None)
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
        # 完整响应已由 h11 确认边界。TLS 关闭由连接层独立限时，不能在返回
        # 正文之前等待对端 close_notify 并耗尽 Collector 的分片接收期限。
        writer.close()


async def fetch_hls(
    url: str, resolve: Resolver, room: str, platform: Platform, *, short_segment: bool = False
) -> tuple[int, str, bytes]:
    if not decimal_id(room) or len(room) > 32:
        raise ValueError("标准房间号无效")
    seen = {url}
    # 只给 Collector 明确标记的短分片首读设置此限时，所有跳转共享。
    window = asyncio.timeout(SEGMENT_FIRST_BYTE_SECONDS if short_segment else None)
    try:
        async with window:
            for _ in range(5):
                status, body, location = await _fetch_once(
                    url, resolve, room, platform, window if short_segment else None
                )
                if location is None:
                    return status, url, body
                target = hls_reference(url, location, platform)
                if target in seen:
                    raise ValueError("HLS 跳转循环")
                seen.add(target)
                url = target
    except TimeoutError:
        if window.expired():
            raise SegmentFirstByteTimeout from None
        raise
    raise ValueError("HLS 跳转超限")
