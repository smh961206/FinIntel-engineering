"""仅处理平台登录及只读核验的私有单跳出口。"""

import asyncio
import json
import os
import socket
from pathlib import Path
from urllib.parse import urlsplit

import h11
from pydantic import BaseModel, ConfigDict, Field

from finintel.auth.egress import ASSETS, Resolver, allowed, avatar_url, challenge_read, pinned_tls
from finintel.auth.platform_credentials import Platform

SOCKET = Path("/run/finintel-auth/egress.sock")
LIMIT = 6 * 1024 * 1024
READS = {
    "passport.bilibili.com": {
        "/login",
        "/x/passport-login/web/qrcode/generate",
        "/x/passport-login/web/qrcode/poll",
    },
    "api.bilibili.com": {"/x/web-interface/nav", "/x/space/wbi/acc/info", "/x/frontend/finger/spi"},
    "api.live.bilibili.com": {"/room/v1/Room/get_info"},
    "www.douyin.com": {
        "/",
        "/aweme/v1/web/user/profile/self/",
        "/aweme/v1/web/user/profile/other/",
        "/passport/web/get_qrcode/",
        "/passport/web/check_qrconnect/",
    },
    "live.douyin.com": {"/webcast/distribution/check_user_live_status/"},
    "webcast.amemv.com": {"/webcast/room/reflow/info/"},
}
RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "access-control-allow-origin",
        "access-control-allow-credentials",
        "content-security-policy",
        "x-content-type-options",
        "cross-origin-resource-policy",
        "referrer-policy",
        "set-cookie",
    }
)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    platform: Platform
    url: str = Field(max_length=8192, repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)


def permitted(platform: Platform, url: str) -> bool:
    if not allowed(platform, url, assets=True):
        return False
    parsed = urlsplit(url)
    host, path = parsed.netloc, parsed.path
    if parsed.fragment or "%" in path or "//" in path or ".." in path:
        return False
    if host in ASSETS[platform]:
        return path.endswith((".js", ".css", ".woff2"))
    if path in READS.get(host, set()):
        return True
    if host == "space.bilibili.com":
        return path[1:].isascii() and path[1:].isdigit()
    if host == "www.douyin.com" and path.startswith("/user/"):
        uid = path[6:]
        return uid.isascii() and uid.replace("-", "").replace("_", "").isalnum()
    return False


async def resolve(host: str) -> tuple[str, ...]:
    results = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return tuple(dict.fromkeys(str(item[4][0]) for item in results))


def request_bytes(req: Request, connection: h11.Connection) -> bytes:
    avatar = avatar_url(req.platform, req.url)
    challenge = challenge_read(req.platform, req.url)
    if challenge and req.headers.get("origin") != "https://www.douyin.com":
        raise ValueError
    if not avatar and not challenge and not permitted(req.platform, req.url):
        raise ValueError
    url = urlsplit(req.url)
    headers = {"host": url.netloc, "connection": "close", "accept-encoding": "identity"}
    for key in ("accept", "user-agent", "accept-language", "origin", "referer", "cookie"):
        if avatar:
            break
        value = req.headers.get(key)
        if not value or (key == "cookie" and (challenge or url.netloc in ASSETS[req.platform])):
            continue
        if key in {"origin", "referer"}:
            if not allowed(req.platform, value):
                continue
            value = "https://" + urlsplit(value).netloc + ("/" if key == "referer" else "")
        headers[key] = value
    target = url.path + ("?" + url.query if url.query else "")
    data = connection.send(h11.Request(method="GET", target=target, headers=list(headers.items())))
    connection.send(h11.EndOfMessage())
    if not data:
        raise ValueError
    return data


async def fetch(req: Request, resolver: Resolver) -> tuple[dict[str, str], bytes]:
    conn = h11.Connection(h11.CLIENT, max_incomplete_event_size=32768)
    raw = request_bytes(req, conn)
    avatar = avatar_url(req.platform, req.url)
    challenge = challenge_read(req.platform, req.url)
    headers: dict[str, str] = {}
    body = bytearray()
    async with pinned_tls(req.platform, req.url, resolver) as (reader, writer):
        writer.write(raw)
        await writer.drain()
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                conn.receive_data(await reader.read(65536))
            elif isinstance(event, h11.Response):
                if event.status_code != 200:
                    raise OSError("平台未返回成功响应")
                for key, value in event.headers:
                    name = key.decode("ascii")
                    if name == "content-encoding" and value != b"identity":
                        raise OSError("不支持该响应编码")
                    if avatar and name != "content-type":
                        continue
                    if name not in RESPONSE_HEADERS:
                        continue
                    if name == "set-cookie" and (
                        challenge or urlsplit(req.url).netloc in ASSETS[req.platform]
                    ):
                        continue
                    if name in headers and name != "set-cookie":
                        raise OSError("响应头重复")
                    headers[name] = (
                        headers[name] + "\n" if name in headers else ""
                    ) + value.decode("latin1")
            elif isinstance(event, h11.Data):
                if len(body) + len(event.data) > (2 * 1024 * 1024 if avatar else LIMIT):
                    raise OSError("响应过大")
                body.extend(event.data)
            elif isinstance(event, h11.EndOfMessage):
                return headers, bytes(body)
            else:
                raise OSError("响应协议不符")


async def serve(path: Path = SOCKET, resolver: Resolver = resolve) -> asyncio.Server:
    slots = asyncio.Semaphore(12)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(10), slots:
                line = await reader.readline()
                if line == b"ready\n":
                    writer.write(b"ready\n")
                else:
                    req = Request.model_validate_json(line)
                    headers, body = await fetch(req, resolver)
                    writer.write(json.dumps([headers, len(body)]).encode() + b"\n" + body)
                await writer.drain()
        except (ValueError, OSError, h11.ProtocolError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_unix_server(handle, path=path, limit=32768, start_serving=False)
    await asyncio.to_thread(path.chmod, 0o600)
    await server.start_serving()
    return server


async def exchange(req: Request, path: Path = SOCKET) -> tuple[dict[str, str], bytes]:
    async with asyncio.timeout(11):
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            writer.write(req.model_dump_json().encode() + b"\n")
            await writer.drain()
            headers, size = json.loads(await reader.readline())
            if not isinstance(headers, dict) or type(size) is not int or not 0 <= size <= LIMIT:
                raise OSError("出口响应无效")
            return headers, await reader.readexactly(size)
        finally:
            writer.close()


async def main() -> None:
    if os.getuid() != 10001 or SOCKET.parent.stat().st_mode & 0o077:
        raise RuntimeError("出口目录权限不符")
    async with await serve() as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
