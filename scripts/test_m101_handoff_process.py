"""M1-01 合成登录页和 HTTP 前端使用独立进程，不访问平台。"""

import asyncio
import secrets
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from unittest.mock import patch
from uuid import uuid4

from m101_handoff_server import collector, compile_client, compile_react, serve_panel
from m101_handoff_wire import Command, Read, Reply, Send, Start, call
from m101_platform_fixture import qr_fixture
from m101_sandbox import check
from playwright.async_api import Browser, Locator, Route, async_playwright

from finintel.auth.handoff import Pointer, Rejected


async def rejected(path: Path, cmd: Command, status: int) -> None:
    try:
        await call(path, cmd)
    except Rejected as exc:
        if exc.status != status:
            raise
    else:
        raise AssertionError("过期命令被接受")


async def pressed(path: Path) -> Read:
    owner = uuid4()
    proof = secrets.token_hex(32)
    start = await call(path, Start(action="start", owner=owner, proof=proof))
    assert start.scan
    read = Read(action="read", owner=owner, proof=proof, scan=start.scan)
    frame = await call(path, read)
    assert frame.generation
    event = Pointer(generation=frame.generation, sequence=1, phase="down", x=24, y=48)
    cmd = Send(
        action="input",
        owner=owner,
        proof=proof,
        scan=start.scan,
        key=secrets.token_hex(32),
        event=event,
    )
    assert (await call(path, cmd)).status == 204
    return read


async def process_checks() -> None:
    async with collector() as (path, child):
        for data in (b'{"action":"navigate"}\n', b"X" * 4096 + b"\n"):
            reader, writer = await asyncio.open_unix_connection(path)
            try:
                writer.write(data)
                await writer.drain()
                assert (
                    Reply.model_validate_json(await asyncio.wait_for(reader.readline(), 2)).status
                    == 400
                )
            finally:
                writer.close()
                await writer.wait_closed()
        old = await pressed(path)
        assert child.stdin
        child.stdin.close()
        assert await asyncio.wait_for(child.wait(), 10) == 0
        await rejected(path, old, 503)
        print("通过：非法消息、超长消息、拖动中 API 管道断开与 Collector 退出", flush=True)
    async with collector() as (path, _):
        await rejected(path, old, 410)
        read = await pressed(path)
        await rejected(path, old, 403)
        await asyncio.sleep(2.3)
        await rejected(path, read, 410)
        print("通过：重启不继承旧操作权、跨会话拒绝、拖动中失联回收", flush=True)

    async with collector() as (path, _):
        read = await pressed(path)
        frame = await call(path, read)
        assert frame.generation
        command = Send(
            action="input",
            owner=read.owner,
            scan=read.scan,
            proof=read.proof,
            key=secrets.token_hex(32),
            event=Pointer(generation=frame.generation, sequence=2, phase="move", x=125, y=48),
        )
        _, writer = await asyncio.open_unix_connection(path)
        writer.write(command.model_dump_json().encode() + b"\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.25)
        await rejected(path, read, 410)
        print("通过：请求写入后直接断开，不重发，原会话撤销", flush=True)


async def verify_test_image(qr: Locator, *, second: bool) -> None:
    matches = await qr.evaluate(
        """async (image, reference) => {
          const sample = new Image();
          sample.src = "data:image/png;base64," + reference;
          await Promise.all([image.decode(), sample.decode()]);
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = 116;
          const ctx = canvas.getContext("2d");
          function pixels(img) {
            ctx.clearRect(0,0,116,116);
            ctx.drawImage(img,0,0);
            return ctx.getImageData(0,0,116,116).data;
          }
          const expected = pixels(sample);
          return image.naturalWidth === 116 && image.naturalHeight === 116 &&
            pixels(image).every((v,i) => v === expected[i]);
        }""",
        qr_fixture(second=second),
    )
    assert matches


async def web(
    browser: Browser,
    script: str,
    *,
    react: bool = False,
    check_container: bool = False,
    external_socket: Path | None = None,
    interrupt: Literal["close", "blur", "repeat", "late", "expiry", "capture"] | None = None,
) -> None:
    repeat = interrupt in ("repeat", "late", "expiry", "capture")
    service = (
        nullcontext((external_socket, None))
        if external_socket is not None
        else collector(repeat=repeat, short_deadline=interrupt == "expiry")
    )
    async with service as (path, _):
        panel = await browser.new_page(service_workers="block")
        panel.set_default_timeout(6000)
        try:
            starts: list[bool] = []
            panel.on(
                "request",
                lambda r: starts.append(True) if r.url.endswith("/auth-sessions") else None,
            )
            async with serve_panel(panel, script, path, react=react) as (origin, _, _):
                if react:
                    button = panel.get_by_role("button", name="开始离线验证")
                    await button.wait_for()
                    assert not starts
                    async with panel.expect_response(
                        lambda r: r.url.endswith("/auth-sessions")
                    ) as created:
                        await button.click()
                    expires = datetime.fromisoformat(
                        (await (await created.value).json())["expires_at"]
                    )
                frame = panel.locator("#frame")
                await frame.wait_for()
                if check_container:
                    check(expected_browsers=1 if external_socket else 2)
                assert len(starts) == 1
                if interrupt == "close":
                    async with panel.expect_response(lambda r: r.url.endswith("/cancel")) as closed:
                        await panel.keyboard.press("Escape")
                    assert (await closed.value).status == 200
                    await frame.wait_for(state="detached")
                    print("通过：React 抽屉退出撤权", flush=True)
                    return
                ready, release, delivered = asyncio.Event(), asyncio.Event(), asyncio.Event()

                async def delay_qr(route: Route) -> None:
                    response = await route.fetch(max_redirects=0)
                    assert response.status == 200
                    ready.set()
                    await release.wait()
                    await route.fulfill(response=response)
                    delivered.set()

                if interrupt in ("blur", "late"):
                    await panel.route(origin + "/api/v1/auth-sessions/*/qr", delay_qr, times=1)
                if repeat:
                    await panel.evaluate("""() => {
                      window.qrCount=0;
                      const revoke=URL.revokeObjectURL.bind(URL);
                      URL.revokeObjectURL=url=>{
                        if(url===window.firstUrl) window.revoked=true;
                        revoke(url);
                      };
                      const create=URL.createObjectURL.bind(URL);
                      URL.createObjectURL=blob=>{
                        window.qrCount++;
                        const url=create(blob);
                        if(window.qrCount===1) window.firstUrl=url;
                        return url;
                      };
                    }""")

                generations: set[str] = set()

                async def drag_frame(*, hold: bool = False) -> None:
                    box = await frame.bounding_box()
                    assert box
                    x, y = box["x"] + 25, box["y"] + 40
                    async with panel.expect_response(
                        lambda r: r.url.endswith("/handoff") and r.request.method == "POST"
                    ) as down:
                        await panel.mouse.move(x, y)
                        await panel.mouse.down()
                    pressed_response = await down.value
                    assert pressed_response.status == 204
                    event = pressed_response.request.post_data_json
                    assert isinstance(event, dict)
                    assert event["sequence"] == 1
                    assert event["generation"] not in generations
                    generations.add(event["generation"])
                    async with panel.expect_response(
                        lambda r: r.url.endswith("/handoff") and r.request.method == "POST"
                    ) as move:
                        await panel.mouse.move(x + 120, y)
                    assert (await move.value).status == 204
                    if not hold:
                        await panel.mouse.up()

                await drag_frame()
                if interrupt == "blur":
                    async with asyncio.timeout(6):
                        await ready.wait()
                        assert await frame.count() == 0
                        async with panel.expect_response(
                            lambda r: r.url.endswith("/cancel")
                        ) as lost:
                            await panel.evaluate("window.dispatchEvent(new Event('blur'))")
                        assert (await lost.value).status == 200
                        release.set()
                        await delivered.wait()
                        await panel.get_by_text("演练已结束，未登录").wait_for()
                        await panel.evaluate(
                            "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))"
                        )
                        assert await frame.count() == 0
                        assert len(starts) == 1
                    print("通过：松手撤图、模拟失焦撤权、延迟二维码未重新展示", flush=True)
                    return
                qr = panel.locator('#frame[data-mode="qr"]')
                if interrupt == "late":
                    await asyncio.wait_for(ready.wait(), 5)
                    await asyncio.sleep(1.25)
                    release.set()
                    await asyncio.wait_for(delivered.wait(), 5)
                else:
                    await qr.wait_for()
                    await verify_test_image(qr, second=False)
                if repeat:
                    await panel.get_by_text("请再次在模拟区域内拖动", exact=True).wait_for()
                    assert await qr.count() == 0
                    assert await panel.evaluate("window.qrCount") == (
                        0 if interrupt == "late" else 1
                    )
                    if interrupt == "repeat":
                        assert await panel.evaluate("window.revoked === true")
                    await panel.locator('#frame[data-mode="manual"]').wait_for()
                    if interrupt in ("capture", "expiry"):
                        commands: list[Send] = []

                        async def observe(socket: Path, command: Command) -> Reply:
                            if isinstance(command, Send):
                                commands.append(command)
                            return await call(socket, command)

                        await frame.evaluate("""i=>i.addEventListener("gotpointercapture",
                            e=>{window.heldPointer=e.pointerId},{once:true})""")
                        with patch("m101_handoff_http.call", observe):
                            await drag_frame(hold=True)
                            assert await panel.evaluate("Number.isInteger(window.heldPointer)")
                            async with panel.expect_response(
                                lambda r: r.url.endswith("/cancel"), timeout=9000
                            ) as stopped:
                                if interrupt == "capture":
                                    await frame.evaluate(
                                        "i=>i.releasePointerCapture(window.heldPointer)"
                                    )
                                    await panel.mouse.move(1, 1)
                                await frame.wait_for(state="detached", timeout=9000)
                            assert (await stopped.value).status == (
                                410 if interrupt == "expiry" else 200
                            )
                            await panel.mouse.up()
                            if interrupt == "expiry":
                                assert datetime.now(UTC) >= expires
                                await panel.get_by_text("演练已过期，未登录").wait_for()
                            else:
                                await panel.get_by_text("演练已结束，未登录").wait_for()
                            assert [c.event.phase for c in commands] == ["down", "move"]
                        previous = commands[-1]
                        late = previous.model_copy(
                            update={
                                "key": secrets.token_hex(32),
                                "event": previous.event.model_copy(
                                    update={"phase": "up", "sequence": 3}
                                ),
                            }
                        )
                        await rejected(path, late, 410)
                        assert len(starts) == 1
                        assert await panel.evaluate("window.qrCount") == 1
                        assert await frame.count() == 0
                        print("通过：二次拖动撤图、迟到松手被拒、未重建会话", interrupt, flush=True)
                        return
                    await drag_frame()
                    await panel.get_by_text("已更新测试二维码，请勿扫码", exact=True).wait_for()
                    await qr.wait_for()
                    await verify_test_image(qr, second=True)
                    assert await panel.evaluate("window.qrCount") == (
                        1 if interrupt == "late" else 2
                    )
                    print("通过：原会话二次验证与重新出码", interrupt, flush=True)
                async with panel.expect_response(lambda r: r.url.endswith("/cancel")) as cancelled:
                    await panel.locator("#cancel").click()
                assert (await cancelled.value).status == 200
                if react:
                    await frame.wait_for(state="detached")
                    await panel.get_by_text("演练已结束，未登录").wait_for()
                    assert len(starts) == 1
                else:
                    assert await frame.get_attribute("src") is None
                print(
                    ("React " if react else "")
                    + "通过：网页经 API 和独立 Collector 拖动、重绘与撤图",
                    flush=True,
                )
        finally:
            await panel.close()


async def main() -> None:
    script = compile_client()
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chrome",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        )
        try:
            react = compile_react()
            await web(browser, react, react=True, interrupt="expiry")
            await web(browser, react, react=True, interrupt="capture")
            await web(browser, react, react=True, interrupt="repeat")
            await web(browser, react, react=True, interrupt="late")
            await web(browser, react, react=True)
            await web(browser, react, react=True, interrupt="close")
            await web(browser, react, react=True, interrupt="blur")
            await web(browser, script)
        finally:
            await browser.close()
    await process_checks()


if __name__ == "__main__":
    asyncio.run(main())
