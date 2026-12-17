"""只操作本次测试自己的沙箱 Chrome。"""

import asyncio
import signal

import pytest
from m101_external_window import FINISH, STOP, async_playwright_context, trial
from m101_manual_window import URL
from playwright.async_api import Error


def test_external_window() -> None:
    asyncio.run(check())


async def check() -> None:
    for case in ("crash", "freeze", "revoke", "finish", "exit", "skip", "cancel", "focus"):
        async with async_playwright_context() as browser:
            async with asyncio.timeout(18), trial(browser) as guard:
                page = guard.page
                assert await guard.valid()
                monitor = asyncio.create_task(guard.watch())
                await page.get_by_text("开始离线演练").click()
                await page.wait_for_url(URL + "scan")
                assert await guard.valid()
                assert guard.index == 1
                if case == "finish":
                    await page.get_by_text("模拟扫码").click()
                    await page.wait_for_url(URL + "again")
                    assert not await page.get_by_text("模拟二维码占位", exact=False).count()
                    await page.get_by_text("完成演练").click()
                    await page.wait_for_url(URL + "done")
                elif case == "exit":
                    await guard.session.send(
                        "Browser.setWindowBounds",
                        {"windowId": guard.window_id, "bounds": {"windowState": "normal"}},
                    )
                elif case == "crash":
                    guard.child.kill()
                elif case == "freeze":
                    guard.child.send_signal(signal.SIGSTOP)
                elif case == "revoke":
                    guard.lease.revoke()
                elif case == "focus":
                    guard.pid = -1
                else:
                    with pytest.raises(Error):
                        await page.goto(URL + ("done" if case == "skip" else "cancel"))
                assert await asyncio.wait_for(monitor, 4) == (FINISH if case == "finish" else STOP)
                if case in ("crash", "freeze", "revoke"):
                    assert not guard.lease.active()
            assert guard.child.returncode is not None
            assert guard.lease.revoked
            assert page.is_closed()
            assert not browser.contexts


def test_owner_disconnect() -> None:
    asyncio.run(owner_disconnect())


async def owner_disconnect() -> None:
    import os
    import sys
    from pathlib import Path

    # 只终止本次启动的窗口所有者。通过零信号观察其两个子进程是否自行退出。
    code = """
import asyncio
from m101_external_window import async_playwright_context, trial

async def owner():
    async with async_playwright_context() as browser, trial(browser) as guard:
        print(guard.child.pid, guard.pid, flush=True)
        await guard.watch()

asyncio.run(owner())
"""
    owner = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, cwd=Path(__file__).parent, stdout=asyncio.subprocess.PIPE
    )
    try:
        assert owner.stdout is not None
        ready = await asyncio.wait_for(owner.stdout.readline(), 20)
        peer, chrome = map(int, ready.split())
        assert peer > 1
        assert chrome > 1
        os.kill(peer, 0)
        os.kill(chrome, 0)
    finally:
        if owner.returncode is None:
            owner.kill()
        await asyncio.wait_for(owner.wait(), 4)
    for pid in (peer, chrome):
        async with asyncio.timeout(12):
            while True:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.1)
