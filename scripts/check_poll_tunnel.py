"""离线浏览器出口实验。仅用 .invalid 合成域名，解析器始终返回回环地址。"""

import asyncio
import tempfile
from pathlib import Path

from finintel.auth.scan_network import browser_proxy, serve_scan
from finintel_poc03.poll_comparison import Probe
from finintel_poc03.poll_replay import HOSTS, REFLOW, ROUTES, STATUS, Mode
from playwright.async_api import Browser, Error, async_playwright
from poll_tunnel_fixture import fixtures, positive


async def check(
    browser: Browser, path: Path, mode: Mode, endpoint: str, seen: list[str]
) -> None:
    # 保留目标类别和接口路径，确保测试不可能使用真实平台域名。
    host = HOSTS[endpoint] + ".invalid"
    only = host.encode() if host.startswith("api.live.bilibili.") else None
    async with browser_proxy(path, only_host=only) as proxy:
        context = await browser.new_context(
            proxy=proxy, service_workers="block", accept_downloads=False
        )
        try:
            url = "https://" + host + endpoint
            seen.clear()
            try:
                if mode == "request":
                    response = await context.request.get(
                        url, max_redirects=0, timeout=4000
                    )
                    if response.status != 502:
                        raise RuntimeError(f"非预期代理状态 {response.status}")
                    await response.dispose()
                else:
                    page = await context.new_page()
                    navigation = await page.goto(url, wait_until="commit", timeout=4000)
                    if not navigation or navigation.status != 502:
                        raise RuntimeError("未拒绝页面请求")
            except Error:
                pass
            if host not in seen:
                raise RuntimeError(f"{mode} {endpoint} 未观察到受控代理请求")
            if only:
                seen.clear()
                try:
                    await context.request.get(
                        "https://other.invalid/", max_redirects=0, timeout=4000
                    )
                except Error:
                    pass
                else:
                    raise RuntimeError("错误放行跨主机请求")
                if "other.invalid" in seen:
                    raise RuntimeError("专用代理未在解析前拒绝其他主机")
        finally:
            await context.close()


async def main() -> None:
    seen: list[str] = []

    async def deny(host: str) -> tuple[str, ...]:
        seen.append(host)
        return ("127.0.0.1",)

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory) / "scan.sock"
        async with (
            fixtures(path.parent) as contexts,
            await serve_scan(path, deny),
            async_playwright() as pw,
        ):
            browser = await pw.chromium.launch(
                chromium_sandbox=True,
                channel="chrome",
                args=[
                    "--disable-quic",
                    "--disable-background-networking",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                ],
            )
            try:
                for (probe, group), (mode, endpoint) in ROUTES.items():
                    await check(browser, path, mode, endpoint, seen)
                    if probe == Probe.LIVE and endpoint == STATUS:
                        await check(browser, path, mode, REFLOW, seen)
                    await positive(browser, path, mode, endpoint, contexts)
                    if probe == Probe.LIVE:
                        await positive(browser, path, mode, REFLOW, contexts)
                    print(
                        probe.value,
                        group,
                        mode,
                        "拒绝回环目标；正向验证",
                        "本地 TLS 与跳转" if mode == "request" else "页面夹具交付",
                    )
            finally:
                await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
