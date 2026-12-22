"""断网联测。使用临时证书、回环合成站点、正式扫码隧道和启用沙箱的 Chromium。"""

import asyncio
import base64
import hashlib
import json
import sys
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from m101_platform_fixture import QR_HTML, qr_fixture
from playwright.async_api import Error, Page, async_playwright

from finintel.auth.browser import BrowserAdapter
from finintel.auth.douyin_scan import LOGIN
from finintel.auth.egress import Resolver
from finintel.auth.handoff import Binding, ManualSession, Pointer
from finintel.auth.platform_sessions import SessionBlocked, Unauthorized, Verdict, douyin_guard
from finintel.auth.poll_errors import VerificationStopped
from finintel.auth.scan_failure import ScanBlocked
from finintel.auth.scan_network import browser_proxy, serve_scan
from finintel.auth.scan_sessions import ScanOutput
from m101_certificate import server_context

SITE_HOSTS = {"www.douyin.com", "static.invalid", "tests-fixture.bytedance.com"}
VERIFY_ID = hashlib.sha256(b"tests-fixture.bytedance.com/verifycenter/captcha/v2").hexdigest()
IDENTITY = {"challenge": False}
PANEL = """<!doctype html><meta charset="utf-8"><body style="margin:0">
<section style="width:380px;height:384px;position:relative;background:white">
<div>请完成下列验证</div><canvas width="280" height="160"></canvas>
<button style="position:absolute;left:20px;bottom:16px;width:70px;height:32px"
  onclick="parent.postMessage('fixture-refreshed','https://www.douyin.com')">刷新</button>
</section></body>"""

HTML = QR_HTML.replace(
    'addEventListener("DOMContentLoaded", refresh);',
    """addEventListener("load", async () => {
        if (!window.plain || !window.query || !window.framed) return;
        const reply = await fetch("/submit", {method:"POST", body:"fixture"});
        if (!reply.redirected || await reply.text() !== "ok") return;
        const panel = document.createElement("iframe");
        panel.src = "https://tests-fixture.bytedance.com/verifycenter/captcha/v2?fixture";
        panel.style.cssText = "position:fixed;left:50%;top:50%;width:380px;height:384px;" +
            "border:0;transform:translate(-50%,-50%)";
        addEventListener("message", event => {
            if (event.origin !== "https://tests-fixture.bytedance.com" ||
                event.source !== panel.contentWindow || event.data !== "fixture-refreshed") return;
            const state = document.body.dataset;
            state.refreshed = String(Number(state.refreshed || 0)+1);
            setTimeout(() => { panel.remove(); refresh(); }, 150);
        });
        document.body.append(panel);
    });""",
).replace(
    "<body>",
    """<body><script src="https://static.invalid/plain.js"></script>
    <script src="https://static.invalid/entry.js?v=1"></script>
    <iframe hidden src="/frame"></iframe>""",
)


async def endpoint(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        method, path, _ = head.split(b"\r\n", 1)[0].decode("ascii").split()
        status = "200 OK"
        mime = "text/html"
        if path == "/unauthorized-fixture":
            status, data = "401 Unauthorized", ""
        elif path == "/read-fixture":
            mime = "application/json"
            if b"passed=1" in head:
                data = '{"status_code":0}'
            else:
                mime += "\r\nSet-Cookie: challenge=1; Path=/; Secure"
                data = '{"verify_required":true}'
        elif path == "/" and b"passed=1" in head and b"sessionid=fixture" in head:
            data = "<script>fetch('/aweme/v1/web/user/profile/self/')</script>"
        elif path == "/" and b"challenge=1" in head:
            page = HTML.replace(
                "panel.remove(); refresh();",
                "document.cookie='passed=1; Secure; Path=/'; panel.remove();",
            )
            data = page.replace("<div>请完成下列验证</div>", "") if IDENTITY["challenge"] else page
        elif path == "/" and b"sessionid=fixture" in head:
            data = "<script>fetch('/aweme/v1/web/user/profile/self/')</script>"
        elif path == "/aweme/v1/web/user/profile/self/" and b"sessionid=fixture" in head:
            mime = "application/json"
            if IDENTITY["challenge"] and b"passed=1" not in head:
                mime += "\r\nSet-Cookie: challenge=1; Path=/; Secure"
                data = '{"verify_required":true}'
            else:
                data = json.dumps({"status_code": 0, "user": {"uid": "123", "sec_uid": "fixture"}})
        elif path == "/user/fixture" and b"sessionid=fixture" in head:
            data = HTML.replace(
                "panel.remove(); refresh();",
                "panel.remove(); fetch('/aweme/v1/web/user/profile/other/');",
            )
        elif path == "/aweme/v1/web/user/profile/other/" and b"sessionid=fixture" in head:
            mime = "application/json"
            data = json.dumps({"status_code": 0, "user": {"uid": "123", "sec_uid": "fixture"}})
        elif path == "/":
            data = HTML
        elif path in {"/plain.js", "/entry.js?v=1"}:
            mime = "application/javascript"
            data = "window.plain=true" if path == "/plain.js" else "window.query=true"
        elif path == "/frame":
            data = "<script>parent.framed=true</script>"
        elif path == "/verifycenter/captcha/v2?fixture":
            data = PANEL
        elif path in {"/submit", "/posted"} and method == "POST":
            if await reader.readexactly(7) != b"fixture":
                return
            if path == "/submit":
                status = "307 Temporary Redirect\r\nLocation: /posted"
            data = "ok"
        elif path == "/passport/web/get_qrcode/":
            mime = "application/json"
            data = json.dumps({"message": "success", "data": {"qrcode": qr_fixture()}})
        else:
            status, data = "404 Not Found", ""
        body = data.encode()
        writer.write(
            (
                f"HTTP/1.1 {status}\r\nContent-Type: {mime}; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
            ).encode()
            + body
        )
        await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        return
    finally:
        writer.close()


async def click_fixture_refresh(manual: ManualSession, task: asyncio.Task[object]) -> None:
    while not manual.active:
        if task.done():
            await task
            raise AssertionError("合成验证窗口未出现")
        await asyncio.sleep(0.05)
    button = next(c for c in manual.controls if c.kind == "refresh")
    for action in ("down", "up"):
        frame = manual.frame()
        assert frame
        assert frame.png
        await manual.send(
            "fixture-refresh-" + frame.generation + action,
            Pointer(
                generation=frame.generation,
                sequence=frame.sequence,
                phase=action,
                precise=True,
                x=(button.left + button.right) / 2,
                y=(button.top + button.bottom) / 2,
            ),
        )


async def verify_read_guards(adapter: BrowserAdapter, state: bytes, owner: Binding) -> None:
    session = adapter.douyin
    access = session.verification
    with pytest.raises(Unauthorized):
        await session.read(state, LOGIN + "unauthorized-fixture")

    # 本人接管后目标已失效，原页面随后交付的正确响应也不能继续使用。
    valid = True

    async def guard() -> None:
        if not valid:
            raise SessionBlocked("STALE", platform="douyin")

    token = douyin_guard.set(guard)
    try:
        read = asyncio.create_task(adapter._douyin_profile("fixture", state))
        await asyncio.wait_for(access.available.wait(), 5)
        assert access.id
        manual = access.access(access.id, owner, claim=True)
        await click_fixture_refresh(manual, read)
        valid = False
        with pytest.raises(SessionBlocked, match="STALE"):
            await read
    finally:
        douyin_guard.reset(token)
    assert not access.id
    assert not session.pending

    # 已消耗一次本人交接的重试页再次出现验证，必须立即停止。
    assert session.account.context
    with pytest.raises(VerificationStopped, match="再次要求"):
        await session._visit(
            session.account.context,
            LOGIN + "user/fixture",
            LOGIN + "aweme/v1/web/user/profile/other/",
            allow_home=False,
        )
    assert not access.id
    assert not session.account.context.pages


async def interrupted_preview(adapter: BrowserAdapter) -> None:
    """松手回显时旧控件失效，下一代控件仍需一次独立的本人操作。"""
    manual = ManualSession(
        Binding(owner=uuid4(), proof="c" * 64),
        uuid4(),
        datetime.now(UTC) + timedelta(seconds=20),
        lambda: None,
    )
    images: list[bytes | None] = []
    screenshot = Page.screenshot
    interrupted = False
    fixture = HTML.replace(
        "setTimeout(() => { panel.remove(); refresh(); }, 150);",
        "if (document.body.dataset.refreshed === '2') { panel.remove(); refresh(); }",
    )

    async def snapshot(page: Page, **options: Any) -> bytes:
        nonlocal interrupted
        if not interrupted and manual.checking and not manual.active and "clip" in options:
            interrupted = True
            frame = next(f for f in page.frames if f.url.startswith("https://tests-fixture."))
            await frame.evaluate("document.body.innerHTML = document.body.innerHTML")
            raise Error("fixture: preview no longer available")
        return await screenshot(page, **options)

    with (
        patch.object(sys.modules[__name__], "HTML", fixture),
        patch.object(Page, "screenshot", snapshot),
    ):
        task = asyncio.create_task(adapter.scan("douyin", ScanOutput(images.append, manual)))
        try:
            async with asyncio.timeout(12):
                await click_fixture_refresh(manual, task)
                while not manual.active:
                    if task.done():
                        await task
                        raise AssertionError("验证仍在但会话已结束")
                    await asyncio.sleep(0.02)
                assert interrupted
                assert not images
                await click_fixture_refresh(manual, task)
                while not images:
                    if task.done():
                        await task
                        raise AssertionError("验证退出后未恢复")
                    await asyncio.sleep(0.02)
                assert images[0]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            manual.close()


async def main() -> None:
    direct = asyncio.Event()
    hosts: set[str] = set()

    async def resolve(host: str) -> tuple[str, ...]:
        raise AssertionError("断网联测不可调用 DNS")

    def trap(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        direct.set()
        writer.close()

    async def connect(
        host: str, resolver: Resolver
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if host not in SITE_HOSTS:
            raise OSError("仅允许合成站点")
        hosts.add(host)
        return await asyncio.open_connection("127.0.0.1", site.sockets[0].getsockname()[1])

    with TemporaryDirectory() as directory:
        path = Path(directory) / "scan.sock"
        trace = Path(directory) / "trace"
        trace.mkdir(mode=0o700)
        (trace / "armed").touch()
        tls, cert = server_context(Path(directory), "www.douyin.com")
        spki = (
            x509.load_pem_x509_certificate(cert.encode())
            .public_key()
            .public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
        pin = base64.b64encode(hashlib.sha256(spki).digest()).decode()
        async with (
            await asyncio.start_server(endpoint, "127.0.0.1", 0, ssl=tls) as site,
            await asyncio.start_server(trap, "127.0.0.1", 0) as listener,
            async_playwright() as driver,
        ):
            browser = await driver.chromium.launch(
                channel="chrome" if sys.platform == "darwin" else "chromium",
                chromium_sandbox=True,
                args=[
                    "--disable-quic",
                    "--disable-background-networking",
                    "--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE 127.0.0.1",
                    f"--ignore-certificate-errors-spki-list={pin}",
                ],
            )
            try:
                with (
                    patch("finintel.auth.scan_network.connect_public", new=connect),
                    patch("finintel.auth.douyin_manual.VERIFY_DOCUMENT", VERIFY_ID),
                    patch("finintel.auth.verification_trace.ROOT", trace),
                ):
                    async with await serve_scan(path, resolve), browser_proxy(path) as proxy:
                        context = await browser.new_context(
                            proxy=proxy, service_workers="block", accept_downloads=False
                        )
                        page = await context.new_page()
                        port = listener.sockets[0].getsockname()[1]
                        with suppress(Error):
                            await page.goto(f"https://127.0.0.1:{port}/", timeout=3000)
                        assert not direct.is_set()
                        await context.close()
                        adapter = BrowserAdapter(
                            browser, resolve=None, intercept=path.with_name("egress.sock")
                        )
                        manual = ManualSession(
                            Binding(owner=uuid4(), proof="a" * 64),
                            uuid4(),
                            datetime.now(UTC) + timedelta(seconds=20),
                            lambda: None,
                        )
                        images: list[bytes | None] = []
                        task = asyncio.create_task(
                            adapter.scan("douyin", ScanOutput(images.append, manual))
                        )
                        try:
                            async with asyncio.timeout(90):
                                await click_fixture_refresh(manual, task)
                                while not images:
                                    if task.done():
                                        await task
                                        raise AssertionError("合成页面未出码")
                                    await asyncio.sleep(0.05)
                                assert images[0]
                                assert not (trace / "armed").exists()
                                assert (trace / "00.png").stat().st_size > 0
                                assert (trace / "00.png").stat().st_mode & 0o077 == 0
                                assert hosts == SITE_HOSTS
                                assert manual.frame() is None
                                page = next(
                                    p for c in browser.contexts for p in c.pages if p.url == LOGIN
                                )
                                assert (
                                    await page.locator("body").get_attribute("data-refreshed")
                                    == "1"
                                )
                                assert await page.locator("iframe:visible").count() == 0
                                await page.context.add_cookies(
                                    [
                                        {
                                            "name": "third",
                                            "value": "fixture",
                                            "url": "https://static.invalid/",
                                        }
                                    ]
                                )
                                await page.evaluate("document.cookie='sessionid=fixture; Secure'")
                                state = await task
                                assert b"static.invalid" not in state
                                assert await adapter.verify("douyin", state) == Verdict.VALID
                                account_context = adapter.douyin.account.context
                                assert account_context
                                assert not account_context.pages
                                access = adapter.douyin.verification
                                read = asyncio.create_task(
                                    adapter._douyin_profile("fixture", state)
                                )
                                await asyncio.wait_for(access.available.wait(), 5)
                                assert access.id
                                duplicate = asyncio.create_task(
                                    adapter._douyin_profile("fixture", state)
                                )
                                other = asyncio.create_task(adapter.verify("douyin", state))
                                await asyncio.sleep(0.05)
                                assert not duplicate.done()
                                assert not other.done()
                                assert adapter.douyin.account.context
                                assert len(adapter.douyin.account.context.pages) == 1
                                owner = Binding(owner=uuid4(), proof="d" * 64)
                                handoff = access.access(access.id, owner, claim=True)
                                await click_fixture_refresh(handoff, read)
                                assert (await read)[1] == "123"
                                assert (await duplicate)[1] == "123"
                                assert await other == Verdict.VALID
                                assert not adapter.douyin.pending
                                await verify_read_guards(adapter, state, owner)
                                recovery = asyncio.create_task(
                                    adapter.douyin.read(state, LOGIN + "read-fixture")
                                )
                                await asyncio.wait_for(access.available.wait(), 25)
                                assert access.id
                                second = access.access(access.id, owner, claim=True)
                                await click_fixture_refresh(second, recovery)
                                assert await recovery == {"status_code": 0}
                                assert not access.id
                                assert adapter.douyin.account.context
                                assert not adapter.douyin.account.context.pages
                                # 身份复核首页首次没有验证控件时，必须再打开官方首页并交接。
                                IDENTITY["challenge"] = True
                                if adapter.douyin.account.context:
                                    await adapter.douyin.account.context.clear_cookies()
                                    await adapter.douyin.account.context.add_cookies(
                                        [
                                            {
                                                "name": "sessionid",
                                                "value": "fixture",
                                                "url": "https://www.douyin.com/",
                                            }
                                        ]
                                    )
                                identity = asyncio.create_task(adapter.verify("douyin", state))
                                available = asyncio.create_task(access.available.wait())
                                done, _ = await asyncio.wait(
                                    {identity, available},
                                    timeout=25,
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                if available not in done:
                                    available.cancel()
                                    outcome: object = "pending"
                                    if identity.done():
                                        try:
                                            outcome = identity.result()
                                        except Exception as exc:
                                            outcome = type(exc).__name__
                                    raise AssertionError(f"身份复核未发起验证交接: {outcome}")
                                assert access.id
                                claimed = access.access(access.id, owner, claim=True)
                                await click_fixture_refresh(claimed, identity)
                                assert await identity == Verdict.VALID
                                assert not access.id
                                IDENTITY["challenge"] = False
                        except BaseException:
                            IDENTITY["challenge"] = False
                            await adapter.douyin.reset()
                            raise
                        finally:
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
                            manual.close()
                        await interrupted_preview(adapter)
                        guest = adapter.douyin.guest.context
                        assert guest
                        assert not guest.pages
                        assert guest is not adapter.douyin.account.context
                        failure = Path(directory) / "failure-trace"
                        failure.mkdir(mode=0o700)
                        (failure / "failure").touch()
                        trial = ManualSession(
                            Binding(owner=uuid4(), proof="b" * 64),
                            uuid4(),
                            datetime.now(UTC) + timedelta(seconds=20),
                            lambda: None,
                        )
                        try:
                            with (
                                patch("finintel.auth.verification_trace.ROOT", failure),
                                pytest.raises(ScanBlocked, match=r"^SCAN_CHALLENGE$"),
                                patch(
                                    "finintel.auth.douyin_scan.operate",
                                    side_effect=Error("detached"),
                                ),
                            ):
                                await adapter.scan("douyin", ScanOutput(images.append, trial))
                            assert [p.name for p in failure.iterdir()] == ["05.png"]
                            assert (failure / "05.png").stat().st_size > 0
                        finally:
                            trial.close()
                        assert adapter.douyin.guest.context is guest
                        assert not guest.pages
                        await adapter.douyin.reset()
                        assert not browser.contexts
            finally:
                await browser.close()
    print(
        "通过断网联测，覆盖回环直连保护、跨域脚本、查询参数、验证子页刷新、POST 重定向及合成出码。"
    )


if __name__ == "__main__":
    asyncio.run(main())
