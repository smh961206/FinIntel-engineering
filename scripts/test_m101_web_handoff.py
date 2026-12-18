"""无网络容器演练，两个独立浏览器上下文之间仅传合成画面和一次输入。"""

import asyncio
import time
from contextlib import AsyncExitStack

from m101_sandbox import check
from m101_web_handoff import STOP, Trial, setup
from playwright.async_api import Browser, async_playwright


def assert_qr(trial: Trial) -> None:
    assert trial.png == trial.scan.expected
    assert trial.png
    assert not trial.generation


async def exercise(browser: Browser, case: str) -> None:
    async with AsyncExitStack() as stack:
        trial = await setup(stack, browser, browser)
        panel = trial.panel
        frame = panel.locator("#frame")
        if case in {"drag", "outside", "blur", "mid_close", "mid_navigation", "mid_cancel"}:
            await gesture(trial, case)
            return
        if case in {"complete", "cancel"}:
            task = asyncio.create_task(trial.run())
            try:
                await frame.wait_for(state="visible")
                assert not trial.png
                await panel.set_viewport_size({"width": 340, "height": 650})
                if case == "cancel":
                    await panel.locator("#cancel").click()
                else:
                    first = trial.generation
                    await frame.click()
                    await panel.locator("#again").wait_for(state="visible")
                    assert_qr(trial)
                    assert await frame.evaluate("i => i.naturalWidth === 116")
                    await panel.locator("#again").click()
                    await panel.get_by_text("请完成第二次模拟验证").wait_for()
                    assert trial.generation != first
                    assert not trial.png
                    await frame.click()
                await asyncio.wait_for(task, 5)
                assert trial.ended
                assert not trial.png
                assert trial.scan.navigations == 1
                assert await frame.get_attribute("src") is None
                if case == "complete":
                    assert await panel.get_by_text("演练完成，未登录").is_visible()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            return
        await trial.start()
        await trial.begin()
        event: dict[str, object] = {
            "phase": "down",
            "generation": trial.generation,
            "sequence": 1,
            "x": 80,
            "y": 30,
        }
        if case in {"double_down", "out_of_order", "overlay", "mid_expired"}:
            await trial.accept(event)
            if case == "double_down":
                event["sequence"] = 2
            else:
                event.update(phase="up", sequence=3 if case == "out_of_order" else 2)
            if case == "overlay":
                await trial.source.evaluate("button.style.pointerEvents='none'")
            elif case == "mid_expired":
                trial.deadline = time.monotonic()
        elif case == "heartbeat":
            await frame.wait_for(state="hidden", timeout=3500)
            assert await frame.get_attribute("src") is None
            assert await panel.evaluate("take()") == "cancel"
            trial.stop()
        elif case == "expired":
            trial.deadline = time.monotonic()
        elif case == "resize":
            await trial.source.evaluate("button.style.width='96px'")
        elif case == "frame":
            await trial.source.evaluate("document.body.append(document.createElement('iframe'))")
        elif case == "navigation":
            await trial.source.evaluate("history.replaceState({}, '', '/')")
        elif case == "stale":
            await trial.accept(event)
            await trial.accept({**event, "phase": "up", "sequence": 2})
            await trial.begin()
        elif case == "replay":
            await trial.accept(event)
        elif case == "disconnect":
            await panel.close()
        else:
            overrides: dict[str, dict[str, object]] = {
                "wrong_session": {"generation": "bad"},
                "bounds": {"x": 320},
                "negative": {"y": -1},
                "sequence": {"sequence": True},
                "up_first": {"phase": "up"},
                "move_first": {"phase": "move"},
                "extra": {"key": "unexpected"},
            }
            event.update(overrides[case])
        await reject(trial, event)


async def gesture(trial: Trial, case: str) -> None:
    panel = trial.panel
    task = asyncio.create_task(trial.run())
    try:
        async with asyncio.timeout(8):
            await panel.set_viewport_size({"width": 340, "height": 650})
            frame = panel.locator("#frame")
            await frame.wait_for()
            rect = await frame.bounding_box()
            assert rect
            x, y = rect["x"], rect["y"] + rect["height"] / 2
            await panel.mouse.move(x + 24, y)
            await panel.mouse.down()
            await trial.source.wait_for_function("held")
            await panel.mouse.move(x + rect["width"] - 32, y, steps=6)
            await trial.source.wait_for_function(
                "parseFloat(button.style.getPropertyValue('--x'))>200"
            )
            if case == "drag":
                await panel.mouse.up()
                await panel.locator("#again").wait_for()
                assert_qr(trial)
                await panel.locator("#cancel").click()
            elif case == "outside":
                await panel.mouse.move(x - 1, y)
            elif case == "blur":
                await panel.evaluate("window.dispatchEvent(new Event('blur'))")
            elif case == "mid_close":
                await panel.close()
            elif case == "mid_cancel":
                await panel.locator("#cancel").evaluate("b=>b.click()")
            else:
                await trial.source.evaluate("history.replaceState({}, '', '/')")
            try:
                await task
            except RuntimeError as exc:
                if case != "mid_navigation" or str(exc) != STOP:
                    raise
            assert trial.ended
            assert trial.source.is_closed()
            assert not trial.pressed
            assert not trial.png
            if case != "drag":
                assert not trial.requested
                assert trial.scan.expected is None
            if not panel.is_closed():
                assert await frame.get_attribute("src") is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def reject(trial: Trial, event: object) -> None:
    try:
        await trial.accept(event)
    except RuntimeError as exc:
        if str(exc) != STOP:
            raise
    else:
        raise AssertionError("未拒绝异常输入")
    assert trial.ended
    assert not trial.png
    assert not trial.generation


async def main() -> None:
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chromium", chromium_sandbox=True)
        try:
            warm = await browser.new_page(offline=True)
            check()
            await warm.close()
            for case in (
                "complete",
                "drag",
                "outside",
                "blur",
                "mid_close",
                "mid_cancel",
                "mid_navigation",
                "up_first",
                "move_first",
                "double_down",
                "out_of_order",
                "overlay",
                "mid_expired",
                "cancel",
                "heartbeat",
                "expired",
                "resize",
                "frame",
                "navigation",
                "stale",
                "replay",
                "disconnect",
                "wrong_session",
                "bounds",
                "negative",
                "sequence",
                "extra",
            ):
                await exercise(browser, case)
                assert not browser.contexts
                print("通过", case, flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
