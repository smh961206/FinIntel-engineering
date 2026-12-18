"""断网容器对照。先验证正式拒绝策略，再独立运行合成接管协议。"""

import asyncio
import socket
import sys
from pathlib import Path
from typing import Literal
from uuid import uuid4

from m101_handoff_wire import Read, Send
from m101_qr_diagnostic import main as diagnostics
from playwright.async_api import async_playwright
from pydantic import ValidationError
from test_m101_handoff_process import web

from finintel.auth.channel import REQUEST, SOCKET
from finintel.auth.handoff import Pointer


def check_isolation() -> None:
    if not __debug__:
        raise RuntimeError("仅允许默认离线检查")
    # Linux 可能保留未启用的隧道设备。IFF_UP 和有效路由均须仅限回环。
    active = {
        name
        for _, name in socket.if_nameindex()
        if int((Path("/sys/class/net") / name / "flags").read_text(), 16) & 1
    }
    assert active == {"lo"}
    for row in Path("/proc/net/route").read_text().splitlines()[1:]:
        assert row.split()[0] == "lo"
    ipv6 = Path("/proc/net/ipv6_route")
    if ipv6.exists():
        for row in ipv6.read_text().splitlines():
            assert row.split()[-1] == "lo"
    assert not SOCKET.exists()
    assert not Path("/run/finintel-egress/egress.sock").exists()
    assert not Path("/run/secrets").exists()


def preflight() -> str:
    if sys.argv[1:]:
        raise RuntimeError("仅允许默认离线检查")
    check_isolation()
    script = sys.stdin.read(2_000_001)
    assert 0 < len(script) <= 2_000_000
    read = Read(action="read", owner=uuid4(), scan=uuid4(), proof="0" * 64)
    send = Send(
        action="input",
        owner=read.owner,
        scan=read.scan,
        proof=read.proof,
        key="1" * 64,
        event=Pointer(phase="down", generation="2" * 32, sequence=1, x=10, y=10),
    )
    for payload in (read.model_dump_json(), send.model_dump_json(), '{"action":"handoff"}'):
        try:
            REQUEST.validate_json(payload)
        except ValidationError:
            continue
        raise AssertionError("正式通道意外接受演练命令")
    print("通过：断网、无服务套接字及密钥挂载、正式命令拒绝")
    return script


async def run(script: str) -> None:
    assert await diagnostics() == 0
    print("通过：正式扫描策略合成回归")
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chromium",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        )
        try:
            cases: tuple[Literal["repeat", "capture", "expiry"], ...] = (
                "repeat",
                "capture",
                "expiry",
            )
            for case in cases:
                await web(browser, script, react=True, check_container=True, interrupt=case)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(run(preflight()))
