"""双平台浏览器与播放查询的临时 HTTPS 通道。TLS 端点只有浏览器客户端和网站。"""

import asyncio
import base64
import re
import secrets
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

import h11

from finintel.auth.egress import Resolver, public, public_hostname
from finintel.auth.read_timeouts import SCAN_CONNECT_TIMEOUT, SCAN_PROXY_TIMEOUT

if TYPE_CHECKING:
    from playwright.async_api import ProxySettings

type Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]
type Connections = set[asyncio.Task[None]]

# 有备选公网地址时给后续地址留出时间，最后一个候选沿用整条通道的剩余时限。
_CONNECT_SLICE = 3.0

_ERRORS = (
    OSError,
    ValueError,
    asyncio.IncompleteReadError,
    asyncio.LimitOverrunError,
    h11.ProtocolError,
)


def valid_host(host: bytes) -> bool:
    return host.isascii() and public_hostname(host.decode("ascii"))


async def connect_public(host: str, resolver: Resolver) -> Stream:
    """只用本次经过检查的解析结果连接。绝不在连接时重新解析主机名。"""
    if not valid_host(host.encode("ascii")):
        raise ValueError
    answers = await resolver(host)
    if not answers or not all(public(ip) for ip in answers):
        raise OSError("非公网目标")
    addresses = tuple(dict.fromkeys(answers))
    for index, address in enumerate(addresses):
        try:
            async with asyncio.timeout(_CONNECT_SLICE if index + 1 < len(addresses) else None):
                reader, writer = await asyncio.open_connection(
                    address, 443, flags=socket.AI_NUMERICHOST
                )
        except OSError:
            continue
        peer = writer.get_extra_info("peername")
        if not peer or peer[:2] != (address, 443):
            writer.close()
            raise OSError("目标地址发生变化")
        return reader, writer
    raise OSError("网站连接失败")


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()


async def _relay(client: Stream, remote: Stream) -> None:
    tasks = [
        asyncio.create_task(_pipe(client[0], remote[1])),
        asyncio.create_task(_pipe(remote[0], client[1])),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _stop(tasks: Connections) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def serve_scan(path: Path, resolver: Resolver) -> asyncio.Server:
    """出口仅监听私有卷。每个浏览器上下文持有一条控制连接，断开即回收。"""
    sessions: dict[bytes, Connections] = {}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote: Stream | None = None
        try:
            async with asyncio.timeout(5):
                line = await reader.readline()
            if line == b"scan\n":
                if len(sessions) >= 8:
                    return
                token = secrets.token_hex(32).encode()
                sessions[token] = set()
                try:
                    writer.write(token + b"\n")
                    await writer.drain()
                    # 专属上下文跨扫码任务复用，控制连接断开时释放所有隧道。
                    await reader.read(1)
                finally:
                    await _stop(sessions.pop(token))
                return
            token, _, host = line.removesuffix(b"\n").partition(b" ")
            tasks = sessions.get(token)
            task = asyncio.current_task()
            if tasks is None or not task or len(tasks) >= 256 or not valid_host(host):
                return
            tasks.add(task)
            try:
                async with asyncio.timeout(SCAN_CONNECT_TIMEOUT):
                    remote = await connect_public(host.decode("ascii"), resolver)
                    writer.write(b"ok\n")
                    await writer.drain()
                await _relay((reader, writer), remote)
            finally:
                tasks.discard(task)
        except _ERRORS:
            return
        finally:
            if remote:
                remote[1].close()
            writer.close()

    server = await asyncio.start_unix_server(handle, path=path, limit=512, start_serving=False)
    await asyncio.to_thread(path.chmod, 0o600)
    await server.start_serving()
    return server


async def _target(reader: asyncio.StreamReader, credential: bytes) -> bytes | None:
    http = h11.Connection(h11.SERVER, max_incomplete_event_size=16384)
    http.receive_data(await reader.readuntil(b"\r\n\r\n"))
    request = http.next_event()
    if not isinstance(request, h11.Request) or request.method != b"CONNECT":
        raise ValueError
    host, _, port = request.target.partition(b":")
    if port != b"443" or not valid_host(host):
        raise ValueError
    auth = [value for name, value in request.headers if name == b"proxy-authorization"]
    if len(auth) != 1 or not secrets.compare_digest(auth[0], credential):
        return None
    return host


@asynccontextmanager
async def browser_proxy(
    path: Path, *, only_host: bytes | None = None
) -> AsyncIterator["ProxySettings"]:
    """Collector 仅向本次浏览器上下文提供临时回环端口。无直连回退。"""
    tasks: Connections = set()
    password = secrets.token_hex(24)
    credential = b"Basic " + base64.b64encode(b"scan:" + password.encode())
    token: bytes

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if not task or len(tasks) >= 256:
            writer.close()
            return
        tasks.add(task)
        remote: Stream | None = None
        try:
            async with asyncio.timeout(SCAN_PROXY_TIMEOUT):
                host = await _target(reader, credential)
                if host is None:
                    writer.write(
                        b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                        b'Proxy-Authenticate: Basic realm="scan"\r\n'
                        b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                    )
                    await writer.drain()
                    return
                if only_host is not None and host != only_host:
                    return
                remote = await asyncio.open_unix_connection(path)
                remote[1].write(token + b" " + host + b"\n")
                await remote[1].drain()
                if await remote[0].readline() != b"ok\n":
                    writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    return
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
            await _relay((reader, writer), remote)
        except _ERRORS:
            return
        finally:
            tasks.discard(task)
            if remote:
                remote[1].close()
            writer.close()

    control, writer = await asyncio.open_unix_connection(path)
    try:
        async with asyncio.timeout(5):
            writer.write(b"scan\n")
            await writer.drain()
            token = (await control.readline()).removesuffix(b"\n")
            if not re.fullmatch(rb"[0-9a-f]{64}", token):
                raise OSError("授权网络不可用")
        server = await asyncio.start_server(handle, "127.0.0.1", 0, limit=16384)
        try:
            port = server.sockets[0].getsockname()[1]
            yield {
                "server": f"http://127.0.0.1:{port}",
                "username": "scan",
                "password": password,
                "bypass": "<-loopback>",
            }
        finally:
            # 先终止已接受的长连接，再等监听器退出，避免取消扫码时等待远端断开。
            server.close()
            await _stop(tasks)
            await server.wait_closed()
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()
