"""正向隔离实验：浏览器驱动仅临时信任当次 .invalid 测试证书。"""

import asyncio
import os
import ssl
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from finintel.auth.scan_network import browser_proxy
from finintel_poc03.poll_replay import HOSTS, Mode
from m101_certificate import server_context
from playwright.async_api import Browser, Route


@asynccontextmanager
async def fixtures(directory: Path) -> AsyncIterator[dict[str, ssl.SSLContext]]:
    certs = directory / "fixture-ca.pem"
    contexts = {}
    with certs.open("w") as stream:
        for host in sorted(set(HOSTS.values())):
            name = host + ".invalid"
            contexts[name], pem = server_context(directory, name)
            stream.write(pem)
    with patch.dict(os.environ, NODE_EXTRA_CA_CERTS=str(certs)):
        yield contexts


async def positive(
    browser: Browser,
    path: Path,
    mode: Mode,
    endpoint: str,
    contexts: dict[str, ssl.SSLContext],
) -> None:
    host = HOSTS[endpoint] + ".invalid"
    url = "https://" + host + endpoint
    received: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
            received.append(head.split(b"\r\n", 1)[0])
            if b"fixture=local" not in head or b"other=isolated" in head:
                raise RuntimeError("目标站点的合成会话隔离失败")
            if b"proxy-authorization:" in head.lower():
                raise RuntimeError("测试代理凭据越界")
            if len(received) == 1:
                writer.write(
                    b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{"ok":true}'
                )
            else:
                writer.write(
                    b"HTTP/1.1 302 Found\r\nLocation: https://other.invalid/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
            await writer.drain()
        finally:
            writer.close()

    async with AsyncExitStack() as stack:
        if mode == "request":
            server = await stack.enter_async_context(
                await asyncio.start_server(serve, "127.0.0.1", 0, ssl=contexts[host])
            )
            port = server.sockets[0].getsockname()[1]

            async def local(
                name: str, resolver: object
            ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
                if name != host:
                    raise OSError("测试外目标")
                return await asyncio.open_connection("127.0.0.1", port)

            # 只替换远端拨号。负向实验在独立阶段使用真实 connect_public 和拒绝解析器。
            stack.enter_context(
                patch("finintel.auth.scan_network.connect_public", new=local)
            )
        proxy = await stack.enter_async_context(
            browser_proxy(path, only_host=host.encode())
        )
        ctx = await browser.new_context(
            proxy=proxy, service_workers="block", accept_downloads=False
        )
        stack.push_async_callback(ctx.close)
        await ctx.add_cookies(
            [
                {"name": "fixture", "value": "local", "url": url},
                {"name": "other", "value": "isolated", "url": "https://other.invalid/"},
            ]
        )
        if mode == "request":
            first = await ctx.request.get(url, max_redirects=0, timeout=4000)
            if first.status != 200 or await first.json() != {"ok": True}:
                raise RuntimeError("合成 TLS 响应未交付")
            second = await ctx.request.get(url, max_redirects=0, timeout=4000)
            if (
                second.status != 302
                or received != [f"GET {endpoint} HTTP/1.1".encode()] * 2
            ):
                raise RuntimeError("重定向未停止或路径错误")
        else:
            page = await ctx.new_page()

            async def fixture(route: Route) -> None:
                if route.request.url == url and route.request.method == "GET":
                    cookies = await route.request.header_value("cookie") or ""
                    if "fixture=local" not in cookies or "other=isolated" in cookies:
                        await route.abort()
                        return
                    await route.fulfill(json={"ok": True})
                elif (
                    route.request.url == "https://" + host + "/user/fixture"
                    and mode != "goto"
                ):
                    await route.fulfill(
                        content_type="text/html",
                        body=f"<script>fetch('{endpoint}')</script>",
                    )
                else:
                    await route.abort()

            await page.route("**/*", fixture)
            async with page.expect_response(url, timeout=4000) as event:
                await page.goto(
                    url if mode == "goto" else "https://" + host + "/user/fixture",
                    timeout=4000,
                )
            response = await event.value
            if response.request.redirected_from or await response.json() != {
                "ok": True
            }:
                raise RuntimeError("合成页面结果无效")
