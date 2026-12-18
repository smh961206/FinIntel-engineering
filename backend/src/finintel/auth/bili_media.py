"""ADR-064、065 单场、无凭证的 B 站 FLV 出口。"""

import asyncio
import logging
import re
import socket
import ssl
from collections.abc import Mapping
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import h11

from finintel.auth.egress import Resolver, public
from finintel.collection.rooms import decimal_id

MEDIA_OK = b"200\n"
MEDIA_DENIED = b"403\n"
LIMIT = 32 * 1024**2


MAX_RECONNECTS = 3


def direct_capture(scope: UUID, env: Mapping[str, str]) -> bool:
    """持续首录需单独指定与试录范围一致的会话，禁止混用旧运行授权。"""
    value = env.get("BILI_CONTINUOUS_SESSION")
    if not value:
        return False
    if value != str(scope) or any(
        env.get(key)
        for key in ("BILI_CONTINUE_FROM", "BILI_REVIEWED_RUN", "BILI_REJECTED_PREFLIGHT")
    ):
        raise ValueError("单场持续录制范围冲突")
    return True


def media_host(url: str) -> str:
    if len(url) > 8192 or not re.fullmatch(r"https://[!-~]+", url) or any(c in url for c in "#\\"):
        raise ValueError("媒体地址不符合要求")
    parts = urlsplit(url)
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,61}[a-z0-9]\.bilivideo\.com", parts.netloc)
        or not re.fullmatch(r"/[a-zA-Z0-9/_-]+\.flv", parts.path)
        or not parts.query
    ):
        raise ValueError("仅允许官方 FLV")
    return parts.netloc


async def relay(
    url: str,
    resolve: Resolver,
    client: asyncio.StreamWriter,
    *,
    room: str,
    continuous: bool = False,
) -> None:
    if not decimal_id(room) or len(room) > 32:
        raise ValueError("标准房间号无效")
    host = media_host(url)
    async with asyncio.timeout(6):
        addresses = await resolve(host)
        if not addresses or not all(public(ip) for ip in addresses):
            raise OSError("非公网出口")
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
            raise OSError("地址变化")
        conn = h11.Connection(h11.CLIENT)
        parts = urlsplit(url)
        writer.write(
            conn.send(
                h11.Request(
                    method="GET",
                    target=(parts.path + "?" + parts.query).encode(),
                    headers=[
                        ("Host", host),
                        ("Referer", "https://live.bilibili.com/" + room),
                        ("Origin", "https://live.bilibili.com"),
                        ("User-Agent", "FinIntel-Collector/1.0"),
                        ("Accept", "*/*"),
                        ("Connection", "close"),
                    ],
                )
            )
            or b""
        )
        writer.write(conn.send(h11.EndOfMessage()) or b"")
        await writer.drain()
        size = 0
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                async with asyncio.timeout(15):
                    chunk = await reader.read(65536 if continuous else min(65536, LIMIT - size))
                if not chunk:
                    return
                size += len(chunk)
                conn.receive_data(chunk)
            elif isinstance(event, h11.Response):
                if event.status_code == 403:
                    client.write(MEDIA_DENIED)
                    await client.drain()
                if event.status_code != 200:
                    logging.getLogger(__name__).warning("B站出口拒绝 HTTP %d", event.status_code)
                    return
                client.write(MEDIA_OK)
                await client.drain()
            elif isinstance(event, h11.Data):
                client.write(event.data)
                await client.drain()
            else:
                return
    finally:
        writer.close()


async def serve_media(
    path: Path, resolve: Resolver, session: UUID, *, continuous: bool = False
) -> asyncio.Server:
    remaining = 1 + MAX_RECONNECTS if continuous else 1
    busy = False

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal remaining, busy
        claimed = False
        try:
            async with asyncio.timeout(5):
                line = (await reader.readline()).decode("ascii").removesuffix("\n")
                scope, room, url = line.split(" ", 2)
                if busy or not remaining or scope != str(session):
                    return
                media_host(url)
                claimed = busy = True
                remaining -= 1
            if continuous:
                await relay(url, resolve, writer, room=room, continuous=True)
            else:
                async with asyncio.timeout(30):
                    await relay(url, resolve, writer, room=room)
        except (OSError, ValueError, h11.ProtocolError) as exc:
            logging.getLogger(__name__).warning("B站出口停止 %s", type(exc).__name__)
            return
        finally:
            if claimed:
                busy = False
            writer.close()

    server = await asyncio.start_unix_server(handle, path=path, limit=9000, start_serving=False)
    await asyncio.to_thread(path.chmod, 0o600)
    await server.start_serving()
    return server
