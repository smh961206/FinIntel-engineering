"""只驱动本次演练的无网络合成按钮。"""

import asyncio
import time
from unittest.mock import patch

import pytest
from m101_handoff import STOP, Handoff, demo, window
from playwright.async_api import Error


def test_handoff() -> None:
    # 此组仅验证浏览器事件和交接，原生窗口另有独立测试。
    with patch.object(Handoff, "unobstructed", autospec=True):
        asyncio.run(exercise())


def test_native_cover() -> None:
    asyncio.run(native_cover())


async def native_cover() -> None:
    async with demo() as (browser, _, checker), window(browser, checker) as trial:
        await trial.switch("normal")
        await asyncio.sleep(0.5)
        try:
            await trial.unobstructed()
        except RuntimeError:
            assert trial.scan.first_failure == "occluded"
            print("原生窗口基线已被覆盖，正向交接阻塞")
        overlay = await asyncio.create_subprocess_exec(checker, str(trial.pid), "cover")
        try:
            async with asyncio.timeout(1.8):
                while True:
                    probe = await asyncio.create_subprocess_exec(
                        checker, str(trial.pid), f"panel={overlay.pid}"
                    )
                    status = await probe.wait()
                    if status == 4:
                        break
                    assert status == 5
                    await asyncio.sleep(0.05)
            with pytest.raises(RuntimeError, match="窗口检查退出 4"):
                await trial.unobstructed()
            assert trial.scan.first_failure == "occluded"
            assert_manual(trial)
        finally:
            await overlay.wait()


def test_transient_target() -> None:
    asyncio.run(transient_target())


async def transient_target() -> None:
    async with demo() as (browser, _, checker), window(browser, checker) as trial:
        # 不启动窗口轮询，验证关闭后依然保留创建事件。
        other = await browser.new_context(offline=True)
        try:
            await other.new_page()
        finally:
            await other.close()
        assert trial.scan.first_failure == "extra_target"
        assert trial.lease.revoked
        assert not trial.isolated()


def assert_manual(trial: Handoff) -> None:
    assert not trial.released
    assert not trial.published


async def exercise() -> None:
    async with demo() as (browser, clean, checker):
        for case in (
            "finish",
            "second",
            "cancel",
            "lost",
            "frame",
            "interrupt",
            "navigation",
            "expired",
            "focus",
            "early_qr",
            "second_tab",
            "other_context",
        ):
            async with window(browser, checker) as trial:
                task = asyncio.create_task(trial.run(clean, second=case == "second"))
                try:
                    async with asyncio.timeout(12):
                        while not trial.visible.is_set():
                            if task.done():
                                await task
                                pytest.fail("验证窗口未打开")
                            await asyncio.sleep(0.05)
                        assert_manual(trial)
                        if case == "second":
                            first = trial.lease
                            await trial.page.locator("#finish").click(timeout=2500)
                            await trial.second_visible.wait()
                            assert_manual(trial)
                            assert first.revoked
                            assert trial.lease.generation != first.generation
                            assert trial.lease.deadline == first.deadline
                            assert not trial.scan.shown
                            await trial.page.locator("#finish").click(timeout=2500)
                        elif case in ("finish", "cancel"):
                            await trial.page.locator("#" + case).click(timeout=2500)
                        elif case == "lost":
                            trial.lease.revoke()
                        elif case == "expired":
                            trial.lease.deadline = time.monotonic()
                        elif case == "focus":
                            await trial.session.send(
                                "Browser.setWindowBounds",
                                {"windowId": trial.wid, "bounds": {"windowState": "minimized"}},
                            )
                        elif case == "second_tab":
                            await trial.page.context.new_page()
                        elif case == "other_context":
                            other = await browser.new_context(offline=True)
                            try:
                                await other.new_page()
                                with pytest.raises(RuntimeError, match=STOP):
                                    await asyncio.wait_for(asyncio.shield(task), 3)
                                assert trial.scan.first_failure in {
                                    "window_identity",
                                    "extra_target",
                                }
                            finally:
                                await other.close()
                        elif case == "early_qr":
                            await trial.page.evaluate("void refresh().catch(() => {})")
                        elif case == "frame":
                            await trial.page.evaluate(
                                "document.body.append(document.createElement('iframe'))"
                            )
                        elif case == "navigation":
                            await trial.page.evaluate("history.replaceState({}, '', '/')")
                        else:
                            task.cancel()
                        if case in ("finish", "second"):
                            await task
                            assert trial.released
                            assert trial.scan.expected
                            assert trial.scan.navigations == 1
                        else:
                            with pytest.raises(
                                (RuntimeError, OSError, Error, asyncio.CancelledError)
                            ):
                                await task
                            assert not trial.released
                            assert trial.scan.expected is None
                        assert trial.ended
                        with pytest.raises(RuntimeError, match=STOP):
                            trial.publish(b"late")
                        assert trial.lease.revoked
                        assert not trial.published
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            assert not browser.contexts
            print("通过", case, flush=True)
