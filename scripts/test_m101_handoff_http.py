"""临时回环服务器和合成登录页，不连接真实服务，不记录请求头或画面。"""

import asyncio
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import patch
from uuid import uuid4

import httpx
from m101_handoff_http import ROOT, HTTPTrial
from m101_handoff_server import compile_client, serve_panel
from playwright.async_api import Browser, async_playwright

from finintel.auth.douyin_scan import LOGIN
from finintel.auth.handoff import HandoffLease, Rejected


@asynccontextmanager
async def serve(browser: Browser, client: str) -> AsyncIterator[tuple[HTTPTrial, str, str, str]]:
    async with AsyncExitStack() as stack:
        source = await browser.new_page(offline=True, service_workers="block")
        panel = await browser.new_page(service_workers="block")
        clean = await browser.new_page(
            offline=True, java_script_enabled=False, service_workers="block"
        )
        for page in (source, panel, clean):
            stack.push_async_callback(page.close)
            page.set_default_timeout(5000)
        trial = HTTPTrial(source, panel, clean)
        await source.context.route("**/*", trial.fixture)
        await source.goto(LOGIN)
        watcher = asyncio.create_task(trial.watch())
        try:
            async with serve_panel(panel, client, trial) as (origin, cookie, csrf):
                yield trial, origin, cookie, csrf
        finally:
            trial.stop()
            await watcher


def assert_withdrawn(trial: HTTPTrial) -> None:
    assert trial.png is None
    assert not trial.pressed


async def browser_round(browser: Browser, script: str) -> None:
    async with serve(browser, script) as (trial, origin, cookie, csrf):
        panel = trial.panel
        frame = panel.locator("#frame")
        await frame.wait_for()
        assert trial.lease
        url = ROOT + "/" + str(trial.lease.scan)
        async with httpx.AsyncClient(
            base_url=origin, trust_env=False, cookies={"finintel_session": cookie}
        ) as other:
            headers = {
                "X-Handoff-Lease": secrets.token_hex(32),
                "Origin": origin,
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "other",
            }
            for path in ("/handoff", "/qr"):
                response = await other.get(url + path, headers=headers)
                assert response.status_code == 403
                assert response.headers["cache-control"] == "no-store"
                assert trial.generation not in response.text
            for path in ("/handoff", "/cancel"):
                event = {"generation": "0" * 32, "sequence": 1, "phase": "down", "x": 1, "y": 1}
                assert (
                    await other.post(
                        url + path, json=event if path == "/handoff" else {}, headers=headers
                    )
                ).status_code == 403
            assert (
                await other.post(ROOT, json={"platform": "douyin"}, headers=headers)
            ).status_code == 409
        box = await frame.bounding_box()
        assert box
        await panel.mouse.move(box["x"] + 20, box["y"] + 40)
        await panel.mouse.down()
        await trial.source.wait_for_function("held")
        await panel.mouse.move(box["x"] + 200, box["y"] + 40, steps=4)
        await trial.source.wait_for_function("parseFloat(button.style.getPropertyValue('--x'))>160")
        await panel.mouse.up()
        await panel.locator('#frame[data-mode="qr"]').wait_for()
        assert trial.png
        assert not trial.frame
        assert trial.scan.navigations == 1
        # 后台再次要求本人操作，网页必须撤销旧图，旧代次不复用。
        original_size = trial.check_size

        async def wait_for_withdrawal() -> None:
            await panel.get_by_text("正在核验", exact=True).wait_for(timeout=1200)
            assert await frame.get_attribute("src") is None
            await original_size()

        with patch.object(trial, "check_size", wait_for_withdrawal):
            await trial.begin()
        await panel.locator('#frame[data-mode="manual"]').wait_for()
        assert_withdrawn(trial)
        assert trial.sequence == 2
        await panel.locator("#cancel").click()
        await frame.wait_for(state="hidden")
        await asyncio.wait_for(trial.stopped.wait(), 1.5)
        assert_withdrawn(trial)
        print("通过：同 Cookie 无操作权拒绝、浏览器拖动、二维码、取消撤图")


def owner_checks() -> None:
    owner, scan, token = uuid4(), uuid4(), secrets.token_hex(32)
    lease = HandoffLease(owner, scan, token, time.monotonic() + 10)
    for actor, target in ((uuid4(), scan), (owner, uuid4())):
        try:
            lease.authorize(actor, target, token)
        except Rejected as exc:
            if exc.status != 403:
                raise
        else:
            raise AssertionError("错误会话取得操作权")
    lease.authorize(owner, scan, token)
    lease.claim("one")
    try:
        lease.claim("two")
    except Rejected as exc:
        if exc.status != 409:
            raise
    else:
        raise AssertionError("并发输入未停止")
    try:
        lease.finish()
    except Rejected as exc:
        if exc.status != 410:
            raise
    else:
        raise AssertionError("过期确认被接受")
    print("通过：跨登录、跨扫码会话、并发冲突和迟到确认")


async def transport(browser: Browser, case: str) -> None:
    async with serve(browser, "") as (trial, origin, cookie, csrf):
        token = secrets.token_hex(32)
        headers = {
            "Origin": origin,
            "X-CSRF-Token": csrf,
            "X-Handoff-Lease": token,
            "Idempotency-Key": "start",
        }
        async with httpx.AsyncClient(
            base_url=origin, trust_env=False, headers=headers, cookies={"finintel_session": cookie}
        ) as client:
            body = {"platform": "douyin"}
            for bad in (
                {"X-CSRF-Token": "bad"},
                {"Origin": "https://wrong.invalid"},
                {"Cookie": "finintel_session=wrong"},
            ):
                assert (await client.post(ROOT, json=body, headers=bad)).status_code == 403
            assert trial.lease is None
            start = await client.post(ROOT, json=body)
            assert start.status_code == 200
            url = ROOT + "/" + start.json()["id"]
            endpoint = url + "/handoff"
            frame = await client.get(endpoint)
            assert frame.status_code == 200
            assert frame.headers["cache-control"] == "no-store"
            assert (await client.get(url + "/qr")).status_code == 404
            data = {
                "generation": frame.json()["generation"],
                "phase": "down",
                "sequence": 1,
                "x": 88,
                "y": 45,
            }
            client.headers["Idempotency-Key"] = "press"
            assert (await client.post(endpoint, json=data)).status_code == 204
            assert trial.pressed
            data.update(sequence=2, phase="up")
            if case == "duplicate":
                assert (await client.post(endpoint, json=data)).status_code == 409
            elif case == "silence":
                await asyncio.wait_for(trial.stopped.wait(), 3)
            elif case == "cancel_race":
                entered = asyncio.Event()
                resume = asyncio.Event()

                async def pause() -> None:
                    entered.set()
                    await resume.wait()

                with patch.object(trial, "check_size", pause):
                    task = asyncio.create_task(
                        client.post(endpoint, json=data, headers={"Idempotency-Key": "up"})
                    )
                    try:
                        await asyncio.wait_for(entered.wait(), 1)
                        assert (
                            await client.post(
                                url + "/cancel", json={}, headers={"Idempotency-Key": "cancel"}
                            )
                        ).status_code == 200
                    finally:
                        resume.set()
                    assert (await task).status_code in {409, 410}
            assert trial.ended
            assert_withdrawn(trial)
            assert not trial.requested
            assert (await client.get(endpoint)).status_code == 410
            print("通过", case)


async def main() -> None:
    owner_checks()
    script = compile_client()
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chrome",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        )
        try:
            await browser_round(browser, script)
            for case in ("duplicate", "silence", "cancel_race"):
                await transport(browser, case)
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
