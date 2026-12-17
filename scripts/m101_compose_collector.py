"""临时内部网络的合成平台适配器。网页测试仅确认合成登录。"""

import asyncio
import signal
from base64 import b64decode
from collections.abc import Callable
from os import environ

from finintel.app_runtime import RuntimeContext
from finintel.auth.browser import LOGIN, OfflineRoute
from finintel.auth.channel import CollectorAuth
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import Verdict
from finintel.auth.scan_sessions import ScanSessions
from finintel.config.models import Role
from finintel.entrypoints.auth_collector import run_authorization


async def resolve_fixture(host: str) -> tuple[str, ...]:
    return ("1.1.1.1",)


async def intercept(route: OfflineRoute) -> None:
    if route.url == LOGIN["bilibili"]:
        await route.fulfill(
            content_type="text/html",
            body='<div class="login-scan-box"><canvas width="96" height="96"></canvas></div>',
        )
    else:
        await route.abort()


class Preview:
    async def verify(self, platform: Platform, storage_state: bytes) -> Verdict:
        return Verdict.UNKNOWN

    async def scan(self, platform: Platform, publish: Callable[[bytes], None]) -> bytes:
        publish(
            b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            )
        )
        await asyncio.Event().wait()
        raise RuntimeError("协议测试不支持登录")


async def channel_only() -> None:
    """独立的通道测试，显式选择，不用于浏览器启动失败时回退。"""
    runtime = await RuntimeContext.build(Role.COLLECTOR)
    try:
        adapter = Preview()
        sessions = await runtime.platform_sessions(adapter)
        scans = ScanSessions(runtime.database, sessions, adapter)
        stop = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        async with CollectorAuth(runtime.database, sessions, scans).serve():
            await stop.wait()
    finally:
        await runtime.close()


if __name__ == "__main__":
    if environ.get("M101_ISOLATED") != "1":
        raise SystemExit("仅用于临时离线验收")
    if environ.get("M101_PROBE") == "channel":
        asyncio.run(channel_only())
    elif environ.get("M101_PROBE") == "web":
        from m101_platform_fixture import Fixture

        asyncio.run(
            run_authorization(
                resolve=resolve_fixture, intercept=Fixture(simulate_scan=True).intercept
            )
        )
    else:
        asyncio.run(run_authorization(resolve=resolve_fixture, intercept=intercept))
