"""只在本地合成页上模拟输入，不连接正式服务。"""

import asyncio
import os

import pytest
from m101_manual_window import URL, exclusive, run
from playwright.async_api import Browser, Error, async_playwright


def test_exclusive() -> None:
    with exclusive(), pytest.raises(BlockingIOError), exclusive():
        pytest.fail("重复进入")
    with exclusive():
        pass


def test_window() -> None:
    asyncio.run(check_window())


async def check_window() -> None:
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chrome",
            headless=os.getenv("M101_DEMO_HEADED") != "1",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND"],
        )
        try:
            for action in (
                "finish",
                "cancel",
                "close",
                "popup",
                "frame",
                "post",
                "origin",
                "reload",
                "timeout",
            ):
                await exercise(browser, action)
                assert not browser.contexts
        finally:
            await browser.close()


async def exercise(browser: Browser, action: str) -> None:
    task = asyncio.create_task(run(browser, 3 if action == "timeout" else 12))
    async with asyncio.timeout(15):
        while not browser.contexts or not browser.contexts[0].pages:
            assert not task.done()
            await asyncio.sleep(0.02)
        ctx = browser.contexts[0]
        page = ctx.pages[0]
        button = page.locator("#next")
        await button.wait_for()
        assert page.url == URL
        assert not await ctx.cookies()
        assert await page.locator("#qr").is_hidden()
        await page.evaluate("document.querySelector('#next').click()")
        assert await page.locator("#qr").is_hidden()
        await button.click()
        assert await page.locator("#qr").is_visible()
        await button.click()
        assert await page.locator("#qr").is_hidden()
        assert await page.locator("body").get_attribute("data-candidate") == "synthetic"
        assert not task.done()
        expected = "窗口关闭或隔离检查失败"
        if action == "finish":
            expected = "演练结束，未授权"
            await button.click()
        elif action == "cancel":
            expected = "已取消"
            await page.locator("#cancel").click()
        elif action == "close":
            await page.close()
        elif action == "post":
            assert await page.evaluate("fetch('/write',{method:'POST'}).then(()=>false,()=>true)")
        elif action == "popup":
            await page.evaluate("void window.open('about:blank')")
        elif action == "frame":
            await page.evaluate("void document.body.appendChild(document.createElement('iframe'))")
        elif action in ("origin", "reload"):
            with pytest.raises(Error):
                await page.goto(URL if action == "reload" else "https://other.invalid/")
        else:
            expected = "已超时"
        assert await task == expected
        assert page.is_closed()
        with pytest.raises(Error):
            await button.click(timeout=300)


def test_process_lock_recovery() -> None:
    import subprocess
    import sys
    from pathlib import Path

    code = """
from m101_manual_window import exclusive
with exclusive():
    print('ready', flush=True)
    input()
"""
    with subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            assert child.stdout is not None
            assert child.stdout.readline().strip() == "ready"
            with pytest.raises(BlockingIOError), exclusive():
                pytest.fail("重复进程进入")
        finally:
            child.kill()
            child.wait(timeout=5)
    with exclusive():
        pass


def test_fullscreen() -> None:
    asyncio.run(check_fullscreen())


async def check_fullscreen() -> None:
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chrome",
            chromium_sandbox=True,
            headless=os.getenv("M101_DEMO_HEADED") != "1",
            args=["--host-resolver-rules=MAP * ~NOTFOUND"],
        )
        try:
            for action in ("finish", "exit", "tab", "shortcut", "blur", "reject"):
                async with asyncio.timeout(20):
                    await fullscreen_case(browser, action)
                assert not browser.contexts
        finally:
            await browser.close()


async def fullscreen_case(browser: Browser, action: str) -> None:
    task = asyncio.create_task(run(browser, 15, fullscreen=True))
    while not browser.contexts or not browser.contexts[0].pages:
        assert not task.done()
        await asyncio.sleep(0.02)
    ctx = browser.contexts[0]
    page = ctx.pages[0]
    gate = page.get_by_text("进入全屏演练")
    await gate.wait_for()
    button = page.locator("#next")
    assert await button.is_hidden()
    await page.evaluate("sessionStorage.setItem('demo','before')")
    if action == "reject":
        await page.evaluate(
            "() => { document.documentElement.requestFullscreen = () => Promise.reject(); }"
        )
    await gate.click()
    expected = "窗口关闭或隔离检查失败"
    if action != "reject":
        await button.wait_for()
        assert await page.evaluate("document.fullscreenElement === document.documentElement")
        await button.click()
        assert await page.locator("#qr").is_visible()
        await button.click()
        assert await page.locator("#qr").is_hidden()
        assert await page.evaluate("sessionStorage.getItem('demo')") == "before"
        assert ctx.pages == [page]
        assert not task.done()
        if action == "finish":
            expected = "演练结束，未授权"
            await button.click()
        elif action == "exit":
            await page.evaluate("document.exitFullscreen()")
        elif action == "tab":
            await page.evaluate("void window.open('about:blank')")
        elif action == "blur":
            await page.evaluate("void window.dispatchEvent(new Event('blur'))")
        elif action == "shortcut":
            await page.keyboard.press("Control+k")
    assert await task == expected, action
    assert page.is_closed()
