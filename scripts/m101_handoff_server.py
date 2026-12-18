"""隔离 HTTP 联调专用，只允许随机回环端口和临时合成身份。"""

import asyncio
import os
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import uvicorn
from m101_handoff_http import HTTPTrial, application
from playwright.async_api import Page, async_playwright

BASE = Path(__file__).resolve().parents[1]


def compile_client() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                str(BASE / "apps/web/node_modules/.bin/tsc"),
                "--target",
                "es2022",
                "--module",
                "esnext",
                "--moduleResolution",
                "bundler",
                "--strict",
                "--outDir",
                tmp,
                str(BASE / "scripts/m101_handoff_client.ts"),
            ],
            check=True,
            cwd=BASE,
        )
        return (
            (Path(tmp) / "m101_handoff_client.js").read_text()
            + """
const lifetime = new AbortController();
document.querySelector("#cancel").addEventListener("click", () => lifetime.abort());
void connect(document.querySelector('meta[name="csrf"]').content,
  {take, render, clearPanel, stop, get ended(){return ended}}, lifetime.signal).catch(stop);
"""
        )


def compile_react() -> str:
    return subprocess.run(
        ["node", "build-handoff.mjs"],
        cwd=BASE / "apps/web",
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    ).stdout


@asynccontextmanager
async def serve_panel(
    panel: Page, client: str, backend: HTTPTrial | Path, *, react: bool = False
) -> AsyncIterator[tuple[str, str, str]]:
    async with AsyncExitStack() as stack:
        sock = stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        cookie, csrf = secrets.token_hex(32), secrets.token_hex(32)
        await panel.context.add_cookies(
            [{"name": "finintel_session", "value": cookie, "url": origin, "httpOnly": True}]
        )
        await panel.context.route(
            "**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort()
        )
        await panel.context.route_web_socket("**/*", lambda ws: ws.close())
        app = application(backend, origin, cookie, csrf, client, react=react)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                lifespan="off",
                access_log=False,
                log_level="critical",
                proxy_headers=False,
                ws="none",
            )
        )
        runner = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if runner.done():
                        await runner
                        raise RuntimeError("回环服务启动失败")
                    await asyncio.sleep(0.03)
            await panel.goto(origin + "/")
            yield origin, cookie, csrf
        finally:
            server.should_exit = True
            await runner


@asynccontextmanager
async def collector(
    *, repeat: bool = False, short_deadline: bool = False
) -> AsyncIterator[tuple[Path, asyncio.subprocess.Process]]:
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="m101-") as tmp:
        path = Path(tmp) / "trial.sock"
        env = {
            key: os.environ[key] for key in ("HOME", "PATH", "TMPDIR", "LANG") if key in os.environ
        }
        if sys.platform == "linux":
            env.update(
                PYTHONPATH=str(BASE / "backend/src"), PLAYWRIGHT_BROWSERS_PATH="/ms-playwright"
            )
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            Path(__file__).with_name("m101_handoff_collector.py"),
            path,
            *(["--repeat"] if repeat else []),
            *(["--short-deadline"] if short_deadline else []),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            if (
                child.stdout is None
                or await asyncio.wait_for(child.stdout.readline(), 30) != b"ready\n"
            ):
                raise RuntimeError("离线 Collector 未就绪")
            if stat.S_IMODE(path.stat().st_mode) != 0o600:
                raise RuntimeError("套接字权限不符")
            yield path, child
        finally:
            if child.stdin:
                child.stdin.close()
            try:
                await asyncio.wait_for(child.wait(), 10)
            except TimeoutError:
                child.kill()
                await child.wait()
                raise
            if child.returncode:
                raise RuntimeError("离线 Collector 异常结束")


async def demo() -> None:
    react = "--react" in sys.argv
    client = compile_react() if react else compile_client()
    async with async_playwright() as driver, collector(repeat="--repeat" in sys.argv) as (path, _):
        browser = await driver.chromium.launch(
            channel="chrome",
            headless=False,
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        )
        try:
            panel = await browser.new_page(service_workers="block")
            async with serve_panel(panel, client, path, react=react):
                await panel.wait_for_function(
                    "document.body.dataset.ended" if react else "ended", timeout=120000
                )
                await asyncio.sleep(0.3)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(demo())
