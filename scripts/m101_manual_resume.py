"""单次断网检查，合成验证控件释放后立即在原页面请求测试码。"""

import asyncio
import logging
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from m101_platform_fixture import QR_HTML, qr_fixture, resolve_fixture
from playwright.async_api import Request, Route, async_playwright

from finintel.auth.browser import BrowserAdapter, OfflineRoute, controlled
from finintel.auth.douyin_scan import LOGIN, QR, DouyinScan, resource_detail
from finintel.auth.handoff import Binding, ManualSession, Pointer
from finintel.auth.navigation_probe import NavigationProbe
from finintel.auth.verification_followup import PASSPORT_HOST, verification_result


async def check_passport_script(manual: ManualSession) -> None:
    url = f"https://{PASSPORT_HOST}/obj/passport-fe/web/chunk~1.js"
    scope = "a" * 32
    for kind, child in (("script", False), ("fetch", False), ("script", True)):
        request = Mock(
            spec=Request,
            url=url,
            method="GET",
            resource_type=kind,
            redirected_from=None,
            frame=Mock(url=LOGIN, parent_frame=Mock() if child else None),
        )
        request.all_headers.return_value = {"cookie": "fixture"}
        route = Mock(spec=Route, request=request)
        with patch("finintel.auth.browser.exchange", return_value=({}, b"void 0")) as exchange:
            await controlled(route, "douyin", Path("fixture"), None, scope=scope, manual=manual)
            if child or kind != "script":
                exchange.assert_not_awaited()
                route.abort.assert_awaited_once()
            else:
                exchange.assert_awaited_once()
                assert exchange.await_args is not None
                sent = exchange.await_args.args[0]
                assert sent.url == url
                assert sent.scope == scope
                assert not sent.headers
                route.fulfill.assert_awaited_once()


def check_restored(scan: DouyinScan) -> None:
    assert scan.attachments == 0
    assert not scan.failed
    assert scan.blocked is None
    assert scan.navigations == 3
    assert not scan.invalid
    assert scan.resume_until == 0


async def check() -> None:
    assert verification_result(b'{"code":5100,"msg":"network secret"}') == "code_5100_network"
    assert verification_result(b'{"code":200,"msg":"success"}') == "code_200_success"
    assert verification_result(b'{"code":123456}') == "unknown"
    assert verification_result(b'{"code":true}') == "unknown"
    assert resource_detail("secret.invalid", "/secret/verify/sdk.js") == "unknown_verify_sdk"

    probe = NavigationProbe("fixture")
    with patch.object(probe, "record") as record:
        event = {
            "request": {"url": "https://verify.zijieapi.com/verify/data/?secret", "method": "POST"},
            "initiator": {"stack": {"callFrames": [{"url": LOGIN, "functionName": "reportError"}]}},
        }
        probe.network(event)
        record.assert_not_called()
        probe.after = True
        probe.network(event)
        record.assert_called_with("post", "verify_data_via_home_report_error")
        assert "secret" not in str(record.call_args_list)

        entry = "https://fixture.zijieapi.com/web/index.js"
        probe.session = Mock()
        probe.entry_finished(entry)
        script = {
            "type": "Script",
            "request": {"url": "https://secret.invalid/web/passport/secret.js", "method": "GET"},
            "initiator": {"stack": {"callFrames": [{"url": entry, "functionName": "secret"}]}},
        }
        probe.network(script)
        record.assert_any_call("passport", "js_plain_via_entry")
        assert any(call.args[0] == "passport_asset" for call in record.call_args_list)
        fault = Mock(stack=f"secret at {entry}:3:4")
        fault.name = "TypeError"
        probe.fault(fault)
        record.assert_any_call("fault", "TypeError_entry")
        assert "secret" not in str(record.call_args_list)
        record.reset_mock()
        probe.network(
            {
                "type": "Script",
                "request": {
                    "url": "https://secret.invalid/passport/web/data?secret",
                    "method": "GET",
                },
            }
        )
        record.assert_any_call("passport", "route_query_unlinked")
        assert all(call.args[0] != "passport_asset" for call in record.call_args_list)
        assert "secret" not in str(record.call_args_list)

    async def fixture(route: OfflineRoute) -> None:
        if route.url == LOGIN:
            content = QR_HTML.replace('addEventListener("DOMContentLoaded", refresh);', "").replace(
                "<body>",
                '<body><section style="width:340px;height:270px;background:white">'
                '<img hidden src="https://example.invalid/captcha/test?fixture=private">'
                '<iframe hidden src="https://example.invalid/blocked"></iframe>'
                '<div>请完成下列验证</div><button style="width:70px;height:44px" '
                'onmouseup="refresh()">测试控件</button>'
                '<button onclick="this.dataset.hit=1">刷新</button>'
                '<button onclick="this.dataset.hit=1">反馈</button></section>',
            )
            await route.fulfill(body=content, content_type="text/html; charset=utf-8")
        elif route.url == QR:
            # 先发出码请求，验证区过一段时间才由页面替换。
            await asyncio.sleep(0.35)
            await route.fulfill(json={"message": "success", "data": {"qrcode": qr_fixture()}})
        else:
            await route.abort()

    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chrome", chromium_sandbox=True)
        adapter = BrowserAdapter(browser, resolve=resolve_fixture, intercept=fixture)
        async with adapter.context("douyin") as context, asyncio.timeout(12):
            page = await context.new_page()
            images: list[bytes | None] = []
            manual = ManualSession(
                Binding(owner=uuid4(), proof="a" * 64),
                uuid4(),
                datetime.now(UTC) + timedelta(seconds=15),
                lambda: None,
            )
            scan = DouyinScan(page, images.append, manual=manual)
            task = asyncio.create_task(scan.run(browser))
            try:
                # 首个子文档被拒绝。第二次挂载和移除在同一次定位轮询中发生。
                while not scan.failed:
                    if task.done():
                        await task
                    await asyncio.sleep(0.02)
                await page.locator("iframe").evaluate("f => f.remove()")
                while not scan.locating:
                    if task.done():
                        await task
                    await asyncio.sleep(0.02)
                await page.evaluate("""() => {
                    const child = document.createElement('iframe');
                    document.body.append(child);
                    child.remove();
                    document.querySelector('button').setAttribute('role','slider');
                }""")
                while not bool(manual.active):
                    if task.done():
                        await task
                    await asyncio.sleep(0.05)
                # 异步事件会更新交接状态，这里只断言当前快照。
                assert bool(manual.checking)
                assert scan.location_epoch == 2
                assert not images
                assert {c.kind for c in manual.controls} == {"refresh", "slider"}
                for kind, label in (("refresh", "刷新"),):
                    button = next(c for c in manual.controls if c.kind == kind)
                    for action in ("down", "up"):
                        frame = manual.frame()
                        assert frame
                        await manual.send(
                            kind + action,
                            Pointer(
                                generation=frame.generation,
                                sequence=frame.sequence,
                                phase=action,
                                precise=True,
                                x=(button.left + button.right) / 2,
                                y=(button.top + button.bottom) / 2,
                            ),
                        )
                    assert not manual.awaiting_submission
                    assert (
                        await page.get_by_text(label, exact=True).get_attribute("data-hit") == "1"
                    )
                    while manual.frame() is None:
                        if task.done():
                            await task
                        await asyncio.sleep(0.02)
                    preview = manual.frame()
                    assert preview
                    assert not preview.controls
                    assert not bool(manual.active)
                    while not manual.active:
                        if task.done():
                            await task
                        await asyncio.sleep(0.05)
                await page.evaluate("""() => {
                    document.querySelector('button').onpointerdown = e => {
                        const rect = document.querySelector('section').getBoundingClientRect();
                        window.mapped = [e.clientX - rect.left, e.clientY - rect.top];
                    };
                }""")
                for phase in ("down", "move", "up"):
                    frame = manual.frame()
                    assert frame
                    await manual.send(
                        phase,
                        Pointer(
                            generation=frame.generation,
                            sequence=frame.sequence,
                            phase=phase,
                            precise=True,
                            x=30.25,
                            y=15.75,
                        ),
                    )
                    await asyncio.sleep(0.18)
                mapped = await page.evaluate("window.mapped")
                assert abs(mapped[0] - 30.25 * 340 / 320) < 0.01
                assert abs(mapped[1] - 15.75 * 270 / 96) < 0.01
                while not images:
                    if task.done():
                        await task
                    await asyncio.sleep(0.05)
                assert not manual.checking
                assert images[0]
                assert manual.frame() is None
                assert page.url == LOGIN
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        async def initial(route: OfflineRoute) -> None:
            assert route.url == LOGIN
            await route.fulfill(body="<html><body></body></html>", content_type="text/html")

        isolated = BrowserAdapter(browser, resolve=resolve_fixture, intercept=initial)
        async with isolated.context("douyin") as context:
            page = await context.new_page()
            manual = ManualSession(
                Binding(owner=uuid4(), proof="b" * 64),
                uuid4(),
                datetime.now(UTC) + timedelta(seconds=15),
                lambda: None,
            )
            await check_passport_script(manual)
            scan = DouyinScan(page, images.append, manual=manual)
            await page.goto(LOGIN)
            await page.reload()
            scan.verifying = True
            scan.login_count = 0
            assert await scan.home_wait_stage(False) == "no_home_signals"
            await page.evaluate("""() => {document.body.innerHTML =
                '<div class="loading">...</div>'}""")
            assert await scan.home_wait_stage(False) == "loading"
            await page.evaluate("""() => {document.body.innerHTML =
                '<nav><a>推荐</a><a>精选</a></nav>'}""")
            assert await scan.home_wait_stage(False) == "home_without_login"
            challenge = Mock(
                spec=Request, url="https://verify.snssdk.com/captcha/verify", method="POST"
            )
            scan.finished(challenge)
            assert scan.resume_until == 0
            manual.confirmed_submission = challenge
            scan.finished(challenge)
            assert scan.resume_until > 0
            assert scan.navigations == 2
            scan.attachments = 2
            scan.failed = True
            scan.blocked = Mock(spec=Request)
            manual.checking = True

            async def navigation_during_diagnostics() -> None:
                assert not manual.checking
                await page.reload()

            with patch.object(scan.trace, "arm", navigation_during_diagnostics):
                await scan.guard()
            check_restored(scan)
            await page.reload()
            assert scan.invalid
        await browser.close()


if __name__ == "__main__":
    with patch.object(logging.getLogger("finintel.auth.douyin_scan"), "warning") as warning:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "armed").touch()
            with patch("finintel.auth.verification_trace.ROOT", root):
                asyncio.run(check())
            assert not (root / "armed").exists()
            assert (root / "00.png").stat().st_size > 0
        assert [entry.args[0] for entry in warning.call_args_list[1:]] == [
            "douyin_qr stage=requested",
            "douyin_qr stage=challenge_closed",
            "douyin_qr stage=published",
            "douyin_qr stage=challenge_closed",
        ]
        warning.assert_any_call(
            "douyin_resource kind=%s group=%s reason=%s",
            "image",
            "challenge_other_captcha_get",
            "origin",
        )
