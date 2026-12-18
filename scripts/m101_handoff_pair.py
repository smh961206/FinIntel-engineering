"""双容器内的离线测试入口，宿主控制消息与演练 DTO 完全分离。"""

import asyncio
import errno
import os
import secrets
import socket
import stat
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from m101_handoff_collector import CollectorTrial, run
from m101_handoff_http import dispatch
from m101_handoff_server import serve_panel
from m101_handoff_wire import Command, Read, Reply, Send, Start, call
from m101_sandbox import check
from playwright.async_api import Response, async_playwright
from test_m101_handoff_container import check_isolation
from test_m101_handoff_process import pressed, rejected, verify_test_image, web

SOCKET = Path("/run/finintel-auth/trial.sock")


def verify_mount(readonly: bool, *, recover: bool = False) -> None:
    check_isolation()
    root = SOCKET.parent
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert root.stat().st_uid == os.getuid() == 10001
    assert bool(os.statvfs(root).f_flag & os.ST_RDONLY) == readonly
    if recover:
        assert not readonly
        assert list(root.iterdir()) == [SOCKET]
        verify_refusals()
        retire_stale(SOCKET)
        print("通过：独占临时卷的失效套接字已回收", flush=True)
    if not readonly:
        assert not list(root.iterdir())
        return
    assert list(root.iterdir()) == [SOCKET]
    assert SOCKET.is_socket()
    assert stat.S_IMODE(SOCKET.stat().st_mode) == 0o600
    try:
        (root / "write-test").touch(exist_ok=False)
    except OSError as exc:
        if exc.errno != errno.EROFS:
            raise
    else:
        raise AssertionError("操作页可写入共享卷")


async def barrier(message: str) -> None:
    print(message, flush=True)
    if await asyncio.to_thread(sys.stdin.buffer.readline, 8) != b"go\n":
        raise RuntimeError("未收到测试同步信号")


async def api(script: str) -> None:
    old = await pressed(SOCKET)
    for change in ({"owner": uuid4()}, {"scan": uuid4()}, {"proof": secrets.token_hex(32)}):
        await rejected(SOCKET, old.model_copy(update=change), 403)
    assert (await call(SOCKET, old)).sequence == 2
    print("通过：只读卷通信、拒绝写入，错误身份、会话和操作权均被拒绝", flush=True)
    await barrier("stop")
    await rejected(SOCKET, old, 503)
    await barrier("restart")
    await asyncio.to_thread(verify_mount, True)
    await rejected(SOCKET, old, 410)
    print("通过：断开时不可用，原路径重启后旧会话失效", flush=True)
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chromium",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        )
        try:
            await web(
                browser,
                script,
                react=True,
                check_container=True,
                interrupt="repeat",
                external_socket=SOCKET,
            )
            await rejected(SOCKET, old, 403)
        finally:
            await browser.close()
    print("通过：新会话重新出码且旧身份仍被拒绝", flush=True)


def retire_stale(path: Path) -> None:
    """调用方已经等待旧进程退出，且只有替代进程持有临时卷写权限。"""
    before = path.lstat()
    if (
        not stat.S_ISSOCK(before.st_mode)
        or before.st_uid != os.getuid()
        or stat.S_IMODE(before.st_mode) != 0o600
        or before.st_nlink != 1
    ):
        raise RuntimeError("拒绝未知文件")
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(0.5)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            pass
        else:
            raise RuntimeError("拒绝替换仍在监听的套接字")
    if not os.path.samestat(before, path.lstat()):
        raise RuntimeError("套接字已更换")
    path.unlink()


def verify_refusals() -> None:
    def unchanged(path: Path) -> None:
        before = path.lstat()
        try:
            retire_stale(path)
        except RuntimeError:
            pass
        else:
            raise AssertionError("错误地接受了非演练残留文件")
        assert os.path.samestat(before, path.lstat())

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        regular = root / "file"
        regular.touch(mode=0o600)
        unchanged(regular)
        endpoint = root / "endpoint"
        with socket.socket(socket.AF_UNIX) as live:
            live.bind(str(endpoint))
            endpoint.chmod(0o600)
            live.listen(1)
            unchanged(endpoint)
        link = root / "link"
        link.symlink_to(endpoint)
        unchanged(link)
        endpoint.chmod(0o660)
        unchanged(endpoint)
        endpoint.chmod(0o600)
        (root / "alias").hardlink_to(endpoint)
        unchanged(endpoint)
    print("通过：保留活动套接字、普通文件、符号链接、异常权限及多硬链接", flush=True)


async def lose_ack(trial: CollectorTrial, cmd: Command) -> Reply:
    reply = await dispatch(trial, cmd)
    if isinstance(cmd, Send) and cmd.event.phase == "move" and reply.status == 204:
        os._exit(71)
    return reply


async def crash_api(script: str) -> None:
    observed: list[Send] = []
    starts: list[Start] = []

    async def observe(path: Path, cmd: Command) -> Reply:
        if isinstance(cmd, Send):
            observed.append(cmd)
        if isinstance(cmd, Start):
            starts.append(cmd)
        return await call(path, cmd)

    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chromium",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        )
        try:
            panel = await browser.new_page(service_workers="block")
            panel.set_default_timeout(6000)
            async with serve_panel(panel, script, SOCKET, react=True):
                with patch("m101_handoff_http.call", observe):
                    start = panel.get_by_role("button", name="开始离线验证")
                    frame = panel.locator("#frame")
                    await start.click()
                    await frame.wait_for()
                    check()
                    box = await frame.bounding_box()
                    assert box
                    x, y = box["x"] + 25, box["y"] + 40
                    await panel.mouse.move(x, y)

                    def is_input(response: Response) -> bool:
                        return (
                            response.url.endswith("/handoff") and response.request.method == "POST"
                        )

                    async with panel.expect_response(is_input) as down:
                        await panel.mouse.down()
                    assert (await down.value).status == 204
                    begin = time.monotonic()
                    async with panel.expect_response(is_input) as lost:
                        await panel.mouse.move(x + 100, y)
                    assert (await lost.value).status == 503
                    await frame.wait_for(state="detached")
                    elapsed = time.monotonic() - begin
                    assert elapsed < 2
                    await panel.mouse.up()
                    await panel.get_by_text("演练服务连接中断，未登录").wait_for()
                    old = observed[-1]
                    read = Read(action="read", owner=old.owner, proof=old.proof, scan=old.scan)
                    await rejected(SOCKET, read, 503)
                    print(f"通过：移动回执中断，{elapsed:.3f} 秒内撤图", flush=True)
                    await barrier("restart")
                    await rejected(SOCKET, read, 410)
                    assert [item.event.phase for item in observed] == ["down", "move"]
                    assert len(starts) == 1
                    assert await frame.count() == 0
                    await panel.get_by_role("button", name="重新打开演练").click()
                    await start.wait_for()
                    assert len(starts) == 1
                    await start.click()
                    await frame.wait_for()
                    assert len(starts) == 2
                    assert starts[-1].proof != old.proof
                    await rejected(SOCKET, read, 403)
                    await frame.click()
                    qr = panel.locator('#frame[data-mode="qr"]')
                    await qr.wait_for()
                    await verify_test_image(qr, second=False)
                    assert observed[-1].scan != old.scan
                    async with panel.expect_response(lambda r: r.url.endswith("/cancel")) as cancel:
                        await panel.locator("#cancel").click()
                    assert (await cancel.value).status == 200
                    await frame.wait_for(state="detached")
                    print("通过：无输入补发、无自动重建，原页面手动重开后新会话出码", flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["crash", "--repeat"]:
        verify_mount(False)
        with patch("m101_handoff_collector.dispatch", lose_ack):
            asyncio.run(run(SOCKET, check_container=True))
        raise RuntimeError("未触发故障")
    elif sys.argv[1:] in (["collector", "--repeat"], ["recover", "--repeat"]):
        verify_mount(False, recover=sys.argv[1] == "recover")
        asyncio.run(run(SOCKET, check_container=True))
        SOCKET.unlink(missing_ok=True)
    elif sys.argv[1:] in (["api"], ["api-crash"]):
        verify_mount(True)
        size = int(sys.stdin.buffer.readline(12))
        assert 0 < size <= 2_000_000
        scenario = crash_api if sys.argv[1] == "api-crash" else api
        asyncio.run(scenario(sys.stdin.buffer.read(size).decode()))
    else:
        raise SystemExit("仅允许固定断网角色")
