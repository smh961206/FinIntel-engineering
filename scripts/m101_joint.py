"""仅由 test_m101_db.sh 显式启用的跨进程离线验收。"""

import asyncio
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from m101_platform_fixture import Fixture, resolve_fixture
from m101_web_handoff import SOURCE
from playwright.async_api import async_playwright, expect
from test_collector_credentials import connect

from finintel.auth.browser import COOKIE, LOGIN, OfflineRoute
from finintel.auth.channel import Command, Reply, call_collector
from finintel.auth.douyin_scan import DouyinScan
from finintel.auth.handoff import HandoffControl, ManualSession, Pointer
from finintel.collection.binding import Bind, Refresh
from finintel.collection.creator_models import AccountView
from finintel.db.models import PlatformAccount
from finintel.entrypoints.auth_api import create_auth_app
from finintel.entrypoints.auth_collector import authorization_service
from finintel.entrypoints.recover import recover
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState

pytest_plugins = ["test_collector_credentials"]
DIST = Path(__file__).resolve().parents[1] / "apps/web/dist"


class JointFixture(Fixture):
    """第一次确认后绑定，第二次确认后换用新会话刷新。"""

    scans = 0
    checks = 0

    def __init__(self) -> None:
        super().__init__()
        self.rooms: list[str] = []
        self.blocked_pages: list[str] = []

    async def intercept(self, route: OfflineRoute) -> None:
        if route.url == LOGIN["douyin"] and self.blocked_pages:
            await route.fulfill(
                content_type="text/html; charset=utf-8", body=self.blocked_pages.pop(0)
            )
            return
        url = urlsplit(route.url)
        params = parse_qs(url.query)
        if url.path.endswith("check_user_live_status/"):
            assert url.hostname == "live.douyin.com"
            self.checks += 1
            cookie = await route.cookie()
            expected = "first" if self.checks == 1 else "renewed"
            assert cookie == "sessionid=" + expected
            assert params["user_ids"] == ["88"]
            data: list[object]
            if self.checks == 1:
                data = [{"user_live": [{"user_id": "89", "live_status": 0}]}]
            elif self.checks == 2:
                data = []
            elif self.checks == 4:
                data = [{"user_live": [{"user_id": "88", "live_status": 0}]}]
            else:
                room = {3: "111", 5: "333", 6: "555"}[self.checks]
                data = [{"user_live": [{"user_id": "88", "live_status": 1, "room_id": room}]}]
            await route.fulfill(json={"status_code": 0, "data": data})
        elif url.path.endswith("reflow/info/"):
            # reflow 属于另一个域，不能携带 .douyin.com 的合成登录态。
            assert url.hostname == "webcast.amemv.com"
            assert await route.cookie() is None
            assert params["sec_user_id"] == ["test-user"]
            (room,) = params["room_id"]
            self.rooms.append(room)
            owner = "other" if room == "333" else "test-user"
            rid = {"111": "222", "333": "444", "555": "666"}[room]
            await route.fulfill(
                json={
                    "status_code": 0,
                    "data": {
                        "room": {
                            "id": room,
                            "status": 2,
                            "owner": {"sec_uid": owner, "web_rid": rid},
                        }
                    },
                }
            )
        else:
            await super().intercept(route)


async def local_control(scan: DouyinScan, manual: ManualSession) -> None:
    """仅本测试的固定按钮，不能处理真实验证或确认登录。"""
    button = scan.page.get_by_role("button", name="点击或拖动后松开", exact=True)
    if not await button.count():
        return
    original = await button.bounding_box()
    assert original == {"x": 0, "y": 0, "width": 320, "height": 96}

    async def receive(event: Pointer) -> None:
        await scan.guard()
        if await button.bounding_box() != original:
            raise RuntimeError("合成按钮已移动")
        if not await button.evaluate(
            "(b,p)=>document.elementFromPoint(p.x,p.y)===b",
            {"x": event.x, "y": event.y},
        ):
            raise RuntimeError("未命中合成按钮")
        await scan.page.mouse.move(event.x, event.y)
        if event.phase == "down":
            await scan.page.mouse.down()
        elif event.phase == "up":
            await scan.page.mouse.up()

    manual.controls = (HandoffControl(kind="slider", left=0, top=0, right=320, bottom=96),)
    await manual.interact(await button.screenshot(), receive)
    await scan.guard()
    assert await scan.page.get_by_text("已完成模拟验证", exact=True).is_visible()
    await scan.page.evaluate("refresh()")


async def serve(path: Path, interrupt: bool) -> None:
    fixture = JointFixture()
    if interrupt or os.environ.get("M101_JOINT_UI") == "1":
        fixture.blocked_pages = [
            "<iframe hidden></iframe><p>请完成下列验证</p>",
            "<iframe hidden></iframe>",
            '<img aria-label="二维码">' * 2,
        ]
    if not interrupt and os.environ.get("M101_JOINT_UI") == "1":
        fixture.blocked_pages.extend([SOURCE, SOURCE])
    async with authorization_service(
        resolve=resolve_fixture,
        intercept=fixture.intercept,
        socket=path,
        channel="chrome",
        offline_manual=local_control,
    ) as (server, browser):
        confirmed = server.confirmed
        verified: AccountView | None = None

        async def inject(cmd: Command | Bind | Refresh) -> Reply:
            nonlocal verified
            reply = await confirmed(cmd)
            if isinstance(cmd, Refresh) and reply.account and reply.account.web_rid:
                verified = reply.account
            if reply.png and not (isinstance(cmd, Command) and cmd.binding):
                platform = "bilibili" if interrupt else "douyin"
                # 只向登录页注入合成 Cookie，不能把独立重绘上下文当作登录上下文。
                matches = [
                    ctx
                    for ctx in browser.contexts
                    if len(ctx.pages) == 1 and ctx.pages[0].url == LOGIN[platform]
                ]
                if matches:
                    (ctx,) = matches
                    fixture.scans += 1
                    value = (
                        "fixture" if interrupt else ("first" if fixture.scans == 1 else "renewed")
                    )
                    await ctx.add_cookies(
                        [
                            {
                                "name": COOKIE[platform],
                                "value": value,
                                "domain": "." + platform + ".com",
                                "path": "/",
                                "secure": True,
                            }
                        ]
                    )
            if interrupt and reply.credential and isinstance(cmd, Command) and cmd.receipt_key:
                # 已提交复用回执，套接字尚未发送响应。
                os.kill(os.getpid(), signal.SIGKILL)
            return reply

        stop = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        with patch.object(server, "confirmed", inject):
            await stop.wait()
        # 用户不能再重查，后台仍须按场次更新。复用同一个隔离浏览器检查后续状态。
        assert verified is not None
        assert server.accounts is not None
        revision = verified.revision
        for state, rid, error, live in (
            ("VERIFIED", "222", None, "OFFLINE"),
            ("INVALID", "222", "TARGET_MISMATCH", "UNKNOWN"),
            ("VERIFIED", "666", None, "LIVE"),
        ):
            result = await server.accounts.refresh(verified.id, revision)
            revision += 1
            assert result.status == live
            async with server.db.session() as db:
                current = await db.get(PlatformAccount, verified.id)
                assert current
                assert current.room_binding_revision == revision
                assert current.room_binding_state == state
                assert current.room_error_code == error
                assert current.web_rid == rid
    assert "/outside" not in fixture.paths
    assert fixture.paths.count("/x/web-interface/nav") >= 2
    assert "/login" not in fixture.paths
    assert fixture.scans == 2
    assert fixture.checks == 6
    assert fixture.rooms == ["111", "333", "555"]


@asynccontextmanager
async def collector(
    path: Path, env: dict[str, str], mode: str
) -> AsyncIterator[asyncio.subprocess.Process]:
    child = await asyncio.create_subprocess_exec(sys.executable, __file__, str(path), mode, env=env)
    try:
        async with asyncio.timeout(20):
            while (await call_collector(path, Command(action="ready"))).status != 200:
                assert child.returncode is None
                await asyncio.sleep(0.1)
        yield child
    finally:
        if child.returncode is None:
            child.terminate()
            try:
                # restart 在收到 SIGTERM 后还需完成 3 次状态和 2 次房间读取。
                # 每次页面读取的上限为 8 秒，另留原有的 8 秒清理时间。
                timeout = 8 + 5 * 8 if mode == "restart" else 8
                await asyncio.wait_for(child.wait(), timeout)
            except TimeoutError:
                child.kill()
                await child.wait()
    assert child.returncode == (-signal.SIGKILL if mode == "interrupt" else 0)


async def waiting(runtime: TaskRuntime) -> UUID:
    task_id = uuid4()
    await runtime.create_task(
        TaskDraft(
            task_id=task_id,
            kind="runtime.fake",
            queue="batch_analysis",
            workflow_key="test",
            workflow_version="1",
            scope_key=str(task_id),
            node_id="fake",
            semantic_inputs={"id": str(task_id)},
            config_signature="test",
            handler="fake",
        )
    )
    claim = await runtime.claim(task_id=task_id, dispatch_generation=1, worker_id="auth")
    assert not hasattr(claim, "reason")
    await runtime.defer_attempt(
        claim,
        state=TaskState.WAITING_AUTH,
        reason="expired",
        result_manifest={"auth_platform": "bilibili"},
    )
    with connect("app") as db:
        db.execute(
            "UPDATE finintel.tasks SET available_at=clock_timestamp() WHERE id=%s",
            (task_id,),
        )
    return task_id


async def scan(client: httpx.AsyncClient, platform: str, key: str) -> str:
    result = await client.post(
        "auth-sessions",
        json={"platform": platform, "reauthorize": True},
        headers={"Idempotency-Key": key},
    )
    assert result.status_code == 200
    url = "auth-sessions/" + str(UUID(result.json()["id"]))
    async with asyncio.timeout(15):
        while True:
            image = await client.get(url + "/qr")
            if image.status_code != 404:
                break
            await asyncio.sleep(0.1)
    assert image.headers["cache-control"] == "no-store"
    assert image.content.startswith(b"\x89PNG")
    return url


async def bind_in_browser(app: FastAPI, sock: socket.socket, origin: str) -> None:
    dist = DIST
    app.mount("/assets", StaticFiles(directory=dist / "assets"))

    @app.get("/creators")
    @app.get("/creators/{creator_id}")
    async def entry() -> FileResponse:
        return FileResponse(dist / "index.html")

    # API 生命周期已由联合测试启动，仅在本机临时端口提供同一应用。
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            lifespan="off",
            log_level="error",
            access_log=False,
            timeout_graceful_shutdown=3,
        )
    )
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if serving.done():
                    raise RuntimeError("本机页面服务未启动")
                await asyncio.sleep(0.05)
        async with async_playwright() as driver:
            browser = await driver.chromium.launch(channel="chrome", chromium_sandbox=True)
            try:
                page = await browser.new_page()
                page.set_default_timeout(12000)
                await page.goto(origin + "/creators")
                if os.environ.get("M101_JOINT_UI") == "1":
                    await page.get_by_role("button", name=re.compile("^平台授权：")).click()
                    card = page.get_by_test_id("platform-credential-douyin")
                    for reason in (
                        "抖音提示需要本人验证",
                        "未确认的子页面",
                        "抖音二维码未通过核验",
                    ):
                        await card.get_by_role("button", name="扫码授权").click()
                        await expect(card.get_by_text(reason)).to_be_visible(timeout=8000)
                        await expect(card.get_by_alt_text("平台授权二维码")).to_have_count(0)
                    dialog = page.get_by_role("dialog", name="抖音安全验证")
                    area = dialog.get_by_alt_text("本人操作区域")
                    qr = card.get_by_alt_text("平台授权二维码")
                    subscriptions: list[str] = []
                    page.on(
                        "request",
                        lambda req: (
                            subscriptions.append(req.headers.get("accept", ""))
                            if req.url.endswith("/handoff") and req.method == "GET"
                            else None
                        ),
                    )
                    for cancel in (True, False):
                        subscriptions.clear()
                        async with page.expect_response(
                            lambda r: r.url.endswith("/auth-sessions")
                        ) as started:
                            await card.get_by_role("button", name="扫码授权").click()
                        session = (await (await started.value).json())["id"]
                        url = origin + "/api/v1/auth-sessions/" + str(UUID(session))
                        await expect(area).to_be_visible(timeout=8000)
                        await expect(qr).to_have_count(0)
                        for suffix in ("/handoff", "/qr", ""):
                            unauthorized = await page.request.get(
                                url + suffix, headers={"X-Handoff-Lease": "0" * 64}
                            )
                            assert unauthorized.status == 403
                        assert (await page.request.get(url + "/handoff")).status == 403
                        invalid_post = await page.request.post(
                            url + "/handoff",
                            headers={
                                "Origin": origin,
                                "Idempotency-Key": "denied",
                                "X-Handoff-Lease": "0" * 64,
                            },
                            data={
                                "phase": "down",
                                "sequence": 1,
                                "generation": "0" * 32,
                                "x": 15,
                                "y": 20,
                            },
                        )
                        assert invalid_post.status in (403, 422)
                        if cancel:
                            async with page.expect_response(
                                lambda r: r.url.endswith("/cancel")
                            ) as closing:
                                await page.keyboard.press("Escape")
                            assert (await closing.value).status == 200
                            await expect(dialog).to_have_count(0)
                            start_button = card.get_by_role("button", name="扫码授权")
                            await expect(start_button).to_be_visible()
                            continue
                        # 超过两秒的静止画面由一次订阅及心跳维持。
                        await asyncio.sleep(2.2)
                        assert subscriptions == ["text/event-stream"]
                        denied = await page.request.get(
                            url + "/handoff",
                            headers={
                                "X-Handoff-Lease": "0" * 64,
                                "Accept": "text/event-stream",
                            },
                        )
                        assert denied.status == 403
                        box = await area.bounding_box()
                        assert box
                        x, y = box["x"] + 24, box["y"] + 40
                        # 仅对合成按钮主动释放一次捕获，确认同一手势还能正常松手。
                        await area.evaluate("""img => {
                            const surface = img.parentElement;
                            surface.addEventListener('gotpointercapture', e => {
                                surface.dataset.pointer = String(e.pointerId);
                            }, {once:true});
                            surface.addEventListener('lostpointercapture', () => {
                                surface.dataset.lost = 'yes';
                            }, {once:true});
                        }""")
                        await page.mouse.move(x, y)
                        await page.mouse.down()
                        await page.mouse.move(x + 30, y)
                        await area.evaluate("""img => {
                            const surface = img.parentElement;
                            surface.releasePointerCapture(Number(surface.dataset.pointer));
                        }""")
                        await page.mouse.move(x + 60, y)
                        assert await area.evaluate("img => img.parentElement.dataset.lost") == "yes"
                        await page.mouse.move(x + 80, y)
                        await page.mouse.up()
                        await expect(area).to_have_count(0)
                        await expect(qr).to_be_visible(timeout=8000)
                        assert await qr.evaluate("i=>i.decode().then(()=>i.naturalWidth===116)")
                        await card.get_by_role("button", name="取消扫码").click()
                        await expect(card.get_by_text("已取消", exact=True)).to_be_visible()
                    await page.keyboard.press("Escape")
                await page.get_by_role("button", name="添加博主").click()
                await page.get_by_role("button", name="只建档案").click()
                await page.get_by_role("textbox", name="博主名称").fill("联合重启")
                await page.get_by_role("button", name="创建档案").click()
                await expect(page.get_by_role("heading", name="添加平台账号")).to_be_visible()
                await page.get_by_label("博主主页地址").fill("https://space.bilibili.com/91")
                await page.get_by_role("button", name="核验并绑定").click()
                await expect(page.get_by_text("123", exact=True)).to_be_visible()
                await expect(page.get_by_text("已绑定", exact=True)).to_be_visible()
                await page.reload()
                await expect(page.get_by_text("123", exact=True)).to_be_visible()
                await expect(page.get_by_text("已绑定", exact=True)).to_be_visible()
                await expect(page.get_by_text("开播状态")).to_have_count(0)
                await expect(page.get_by_role("checkbox", name="B站作品监控")).to_be_checked()
            finally:
                await browser.close()
    finally:
        server.should_exit = True
        await serving


async def bind_after_restart(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "creators",
        json={"name": "联合重启"},
        headers={"Idempotency-Key": "joint-creator"},
    )
    created.raise_for_status()
    url = "creators/" + created.json()["id"] + "/accounts"
    bound = await client.post(
        url,
        headers={"Idempotency-Key": "joint-bind"},
        json={
            "platform": "bilibili",
            "profile_url": "https://space.bilibili.com/91",
            "live_enabled": True,
            "publication_enabled": True,
        },
    )
    bound.raise_for_status()
    (row,) = (await client.get(url)).json()["items"]
    assert row["id"] == bound.json()["id"]
    assert row["external_id"] == "91"
    assert row["room_binding_state"] == "VERIFIED"
    assert row["room_id"] == "123"
    assert row["live_status"] == "OFFLINE"


async def confirm(client: httpx.AsyncClient, platform: str, key: str) -> None:
    url = await scan(client, platform, key)
    async with asyncio.timeout(12):
        while True:
            state = (await client.get(url)).json()["state"]
            if state == "confirmed":
                break
            assert state in ("pending", "scanned")
            await asyncio.sleep(0.1)
    assert (await client.get(url + "/qr")).status_code == 404


async def check_douyin(client: httpx.AsyncClient) -> None:
    await confirm(client, "douyin", "joint-first")
    created = await client.post(
        "creators", json={"name": "抖音重登"}, headers={"Idempotency-Key": "dy-creator"}
    )
    created.raise_for_status()
    url = "creators/" + created.json()["id"] + "/accounts"
    bound = await client.post(
        url,
        headers={"Idempotency-Key": "dy-bind"},
        json={
            "platform": "douyin",
            "profile_url": "https://www.douyin.com/user/test-user",
            "live_enabled": True,
            "publication_enabled": True,
        },
    )
    bound.raise_for_status()
    (row,) = (await client.get(url)).json()["items"]
    account = AccountView.model_validate(row)
    assert account.external_id == "test-user"
    assert account.platform_user_id == "88"
    assert account.room_binding_state == "UNRESOLVED"
    assert account.web_rid is None
    assert account.live_status == "OFFLINE"
    assert account.room_error_code is None
    await confirm(client, "douyin", "joint-renew")
    refresh = f"accounts/{account.id}/room-binding/refresh"
    for state, rid, error, live in (
        ("UNKNOWN", None, "STATUS_UNKNOWN", "UNKNOWN"),
        ("VERIFIED", "222", None, "LIVE"),
    ):
        revision = account.revision
        headers = {
            "Idempotency-Key": f"dy-refresh-{revision}",
            "If-Match": f'"account-revision-{revision}"',
        }
        response = await client.post(refresh, headers=headers)
        response.raise_for_status()
        account = AccountView.model_validate(response.json())
        assert account.revision == revision + 1
        assert account.room_id is None
        assert account.web_rid == rid
        assert account.room_binding_state == state
        assert account.room_error_code == error
        assert account.live_status == live
        (current,) = (await client.get(url)).json()["items"]
        assert AccountView.model_validate(current) == account
    stale = await client.post(refresh, headers={**headers, "Idempotency-Key": "dy-stale"})
    assert stale.status_code == 412
    locked = await client.post(
        refresh,
        headers={
            "Idempotency-Key": "dy-locked",
            "If-Match": f'"account-revision-{account.revision}"',
        },
    )
    assert locked.status_code == 409
    (saved,) = (await client.get(url)).json()["items"]
    assert AccountView.model_validate(saved) == account
    with connect("app") as db:
        rows = db.execute(
            "SELECT changes->>'status' FROM finintel.audit_log "
            "WHERE operation='account.room_checked' AND object_id=%s "
            "ORDER BY (changes->>'revision')::int",
            (account.id,),
        ).fetchall()
    assert [row[0] for row in rows] == [
        "OFFLINE",
        "UNKNOWN",
        "LIVE",
    ]


async def exercise(path: Path, env: dict[str, str], sock: socket.socket | None) -> None:
    app = create_auth_app(socket=path)
    origin = os.environ.get("FININTEL_PUBLIC_ORIGIN", "http://localhost:8080")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=origin + "/api/v1/",
            headers={"Origin": origin},
        ) as client,
    ):
        runtime = app.state.task_runtime
        client.headers["X-CSRF-Token"] = (await client.get("session")).json()["csrf_token"]
        task_id = await waiting(runtime)
        async with collector(path, env, "interrupt") as child:
            await confirm(client, "bilibili", "joint-bilibili")
            for code in ("SCAN_CHALLENGE", "SCAN_FRAME", "SCAN_QR_REJECTED"):
                response = await client.post(
                    "auth-sessions",
                    json={"platform": "douyin", "reauthorize": True},
                    headers={"Idempotency-Key": "blocked-" + code},
                )
                response.raise_for_status()
                url = "auth-sessions/" + str(UUID(response.json()["id"]))
                async with asyncio.timeout(8):
                    while True:
                        current = (await client.get(url)).json()
                        if current["state"] != "pending":
                            break
                        assert "failure_code" not in current
                        await asyncio.sleep(0.1)
                assert current["state"] == "failed"
                assert current["failure_code"] == code
                assert current["qr_url"] is None
                assert (await client.get(url + "/qr")).status_code == 404
            pending = await scan(client, "douyin", "joint-interrupted")
            body = {"platform": "bilibili"}
            headers = {"Idempotency-Key": "joint-reuse"}
            lost = await client.post("auth-sessions", json=body, headers=headers)
            assert lost.status_code == 503
            assert await asyncio.wait_for(child.wait(), 5) == -signal.SIGKILL
        assert (await client.get("credentials")).status_code == 503
        assert (await client.get("fake/credentials")).status_code == 404
        # 无 Collector 时仍能靠持久回执重放。
        replay = await client.post("auth-sessions", json=body, headers=headers)
        assert replay.status_code == 200
        assert replay.json()["reusable"] is True
        assert (await runtime.get_task(task_id)).task.state == TaskState.WAITING_AUTH
        async with collector(path, env, "restart"):
            expired = (await client.get(pending)).json()
            assert expired["state"] == "expired"
            assert "failure_code" not in expired
            assert (await client.get(url)).json()["failure_code"] == "SCAN_QR_REJECTED"
            assert (await client.get(pending + "/qr")).status_code == 404
            assert (
                await client.post("auth-sessions", json=body, headers=headers)
            ).json() == replay.json()
            async with asyncio.timeout(48):
                while True:
                    task = (await runtime.get_task(task_id)).task
                    if task.state != TaskState.WAITING_AUTH:
                        break
                    await asyncio.sleep(0.5)
            assert task.state == TaskState.QUEUED
            assert task.dispatch_generation == 2
            if sock is None:
                await bind_after_restart(client)
            else:
                await bind_in_browser(app, sock, origin)
            await check_douyin(client)


@pytest.mark.usefixtures("collector_env")
def test_browser_disconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as env:
        for field in ("PLATFORM_KEY_FILE", "COLLECTOR_DB_PASSWORD_FILE"):
            env.delenv("FININTEL_" + field)
        asyncio.run(recover())

    async def disconnect(path: Path) -> None:
        ready = Command(action="ready")
        with pytest.RaisesGroup(pytest.RaisesExc(RuntimeError, match="授权浏览器已断开")):
            async with authorization_service(
                resolve=resolve_fixture,
                intercept=Fixture().intercept,
                socket=path,
                channel="chrome",
            ) as (_, browser):
                assert (await call_collector(path, ready)).status == 200
                await browser.close()
                await asyncio.wait_for(asyncio.Event().wait(), 5)
        assert (await call_collector(path, ready)).status == 503
        assert not await asyncio.to_thread(path.exists)

    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        asyncio.run(disconnect(Path(folder) / "disconnect.sock"))


@pytest.mark.usefixtures("collector_env")
def test_joint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.startswith("FININTEL_")
        or k in {"PATH", "PYTHONPATH", "HOME", "TMPDIR", "LANG", "M101_TEST_PORT"}
    }
    for field in ("PLATFORM_KEY_FILE", "COLLECTOR_DB_PASSWORD_FILE"):
        monkeypatch.delenv("FININTEL_" + field)
    asyncio.run(recover())
    for field in ("SESSION_KEY_FILE", "PROVIDER_KEY_FILE"):
        key_file = tmp_path / field
        key_file.write_bytes((tmp_path / "platform_key").read_bytes())
        key_file.chmod(0o400)
        monkeypatch.setenv("FININTEL_" + field, str(key_file))
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path = Path(folder) / "joint.sock"
        if os.environ.get("M101_JOINT_UI") == "1":
            dist = tmp_path / "web"
            subprocess.run(
                ["node_modules/.bin/vite", "build", "--outDir", str(dist)],
                cwd=DIST.parent,
                env={
                    key: os.environ[key]
                    for key in ("PATH", "HOME", "TMPDIR", "LANG")
                    if key in os.environ
                },
                check=True,
            )
            monkeypatch.setattr(sys.modules[__name__], "DIST", dist)
            env["M101_JOINT_UI"] = "1"
        if os.environ.get("M101_BROWSER") == "1" or env.get("M101_JOINT_UI") == "1":
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
                monkeypatch.setenv("FININTEL_PUBLIC_ORIGIN", origin)
                monkeypatch.setenv("FININTEL_ALLOWED_ORIGINS", origin)
                asyncio.run(exercise(path, env, sock))
        else:
            asyncio.run(exercise(path, env, None))


if __name__ == "__main__":
    if (
        os.environ.get("M101_TEST_PORT") != os.environ.get("FININTEL_DB_PORT")
        or os.environ.get("FININTEL_DB_HOST") != "127.0.0.1"
        or not os.environ.get("M101_TEST_PORT")
    ):
        raise SystemExit("仅允许临时本机 PG17")
    asyncio.run(serve(Path(sys.argv[1]), sys.argv[2] == "interrupt"))
