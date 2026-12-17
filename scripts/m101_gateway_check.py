"""无网络、无密钥的临时容器内验证真实浏览器、Unix 通道和回环 TCP/TLS。"""

import asyncio
import os
import ssl
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from m101_sandbox import check
from playwright.async_api import async_playwright

from finintel.auth.browser import BrowserAdapter
from finintel.auth.gateway import Request, serve
from finintel.auth.platform_sessions import Verdict
from m101_certificate import server_context


async def check_space(adapter: BrowserAdapter, state: bytes) -> None:
    cors = True

    async def response(req: Request, path: Path) -> tuple[dict[str, str], bytes]:
        if req.url == "https://space.bilibili.com/91":
            return {"content-type": "text/html"}, (
                b"<script>fetch('https://api.bilibili.com/x/space/wbi/acc/info?mid=91',"
                b"{credentials:'include'})</script>"
            )
        if req.url != "https://api.bilibili.com/x/space/wbi/acc/info?mid=91":
            raise OSError
        return {
            "content-type": "application/json",
            "access-control-allow-origin": "https://space.bilibili.com" if cors else "null",
            "access-control-allow-credentials": "true",
        }, b'{"code":0,"data":{"mid":91,"live_room":{"roomid":123}}}'

    with patch("finintel.auth.browser.exchange", new=response):
        assert await adapter.user_id("bilibili", "91", state) == "91"
        cors = False
        try:
            await adapter.user_id("bilibili", "91", state)
        except OSError:
            pass
        else:
            raise AssertionError("跨域不符时不得采用候选正文")


async def main() -> None:
    seen: list[str] = []
    status = 200

    async def endpoint(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            assert request.startswith(b"GET /x/web-interface/nav HTTP/1.1")
            assert b"cookie: SESSDATA=fixture" in request
            seen.append("nav")
            body = b'{"code":0,"data":{"isLogin":true,"mid":91}}'
            writer.write(
                f"HTTP/1.1 {status} Reply\r\n".encode()
                + (
                    b"Location: https://api.bilibili.com/x/web-interface/nav\r\n"
                    if status == 302
                    else b""
                )
                + b"Set-Cookie: marker1=a; Path=/; Secure; HttpOnly; Domain=.bilibili.com\r\n"
                + b"Set-Cookie: marker2=b; Path=/; Secure; HttpOnly; Domain=.bilibili.com\r\n"
                + f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        finally:
            writer.close()

    async def resolve(host: str) -> tuple[str, ...]:
        assert host == "api.bilibili.com"
        return ("127.0.0.1",)

    state = (
        b'{"cookies":[{"name":"SESSDATA","value":"fixture","domain":".bilibili.com",'
        b'"path":"/","secure":true}],"origins":[]}'
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / "egress.sock"
        tls, pem = server_context(root, "api.bilibili.com")
        trusted = ssl.create_default_context(cadata=pem)
        async with (
            await asyncio.start_server(endpoint, "127.0.0.1", 443, ssl=tls),
            async_playwright() as driver,
        ):
            browser = await driver.chromium.launch(channel="chromium", chromium_sandbox=True)
            adapter = BrowserAdapter(browser, resolve=None, intercept=target)
            try:
                await check_space(adapter, state)
                async with await serve(target, resolve):
                    assert await adapter.verify("bilibili", state) == Verdict.UNKNOWN
                    assert not seen
                    # 仅在无网测试中用回环代替公网地址，实际 TLS 和 peername 不替换。
                    with (
                        patch(
                            "finintel.auth.egress.public", side_effect=lambda ip: ip == "127.0.0.1"
                        ),
                        patch("ssl.create_default_context", return_value=trusted),
                    ):
                        assert await adapter.verify("bilibili", state) == Verdict.VALID
                        async with adapter.context("bilibili", state) as ctx:
                            page = await ctx.new_page()
                            await page.goto("https://api.bilibili.com/x/web-interface/nav")
                            names = {cookie["name"] for cookie in await ctx.cookies()}
                            assert {"marker1", "marker2"} <= names
                        status = 302
                        assert await adapter.verify("bilibili", state) == Verdict.UNKNOWN
                        async with adapter.context("bilibili") as ctx:
                            await ctx.new_page()
                            check()
                assert await adapter.verify("bilibili", state) == Verdict.UNKNOWN
                assert seen == ["nav", "nav", "nav"]
                print("通过：回环隔离、Unix 和 TCP/TLS、拒绝跳转和直连回退")
            finally:
                await browser.close()


if __name__ == "__main__":
    assert os.getuid() == 10001
    assert not Path("/run/secrets").exists()
    assert len(Path("/proc/net/route").read_text().splitlines()) == 1
    for flags in Path("/sys/class/net").glob("*/flags"):
        if flags.parent.name != "lo":
            assert not int(flags.read_text(), 16) & 1
    asyncio.run(main())
