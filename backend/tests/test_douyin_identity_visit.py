"""抖音身份复核在本地合成页上的观察与补读，不访问真实平台。"""

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from playwright.async_api import Browser, BrowserContext, async_playwright

from finintel.auth.browser import BrowserAdapter, OfflineRoute
from finintel.auth.douyin_session import DouyinSession
from finintel.auth.live_endpoints import BILI_IDENTITY_ENDPOINT, ROOM_ENDPOINT
from finintel.auth.platform_sessions import Unauthorized, Verdict
from finintel.auth.poll_errors import PollTemporary

pytest.importorskip("playwright.async_api")


class IdentitySite:
    def __init__(self) -> None:
        self.auto_fetch = False
        self.status = 200
        self.require_aid = False
        self.hits = 0
        self.body_delay = 0.0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            path = request.split(b"\r\n", 1)[0].decode("ascii").split()[1]
            if path.startswith("/aweme/v1/web/user/profile/self"):
                self.hits += 1
                ready = (not self.require_aid) or "aid=6383" in path
                body = json.dumps(
                    {
                        "status_code": 0 if ready else 8,
                        "user": {"uid": "123", "sec_uid": "fixture"},
                    }
                ).encode()
                status = f"{self.status} OK" if self.status == 200 else f"{self.status} ERR"
                mime = "application/json"
            else:
                script = (
                    "<script>fetch('/aweme/v1/web/user/profile/self/')</script>"
                    if self.auto_fetch
                    else ""
                )
                body = f"<html><body>identity{script}</body></html>".encode()
                status = "200 OK"
                mime = "text/html"
            writer.write(
                (
                    f"HTTP/1.1 {status}\r\nContent-Type: {mime}\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                ).encode()
            )
            if mime == "application/json" and self.body_delay:
                writer.write(body[:1])
                await writer.drain()
                await asyncio.sleep(self.body_delay)
                body = body[1:]
            writer.write(body)
            await writer.drain()
        finally:
            writer.close()


@asynccontextmanager
async def identity_browser() -> AsyncIterator[tuple[Browser, DouyinSession, str, IdentitySite]]:
    if sys.platform == "darwin" and os.environ.get("CODEX_SANDBOX") == "seatbelt":
        pytest.fail("浏览器测试未执行。请为该用例申请 require_escalated 后再运行。", pytrace=False)
    site = IdentitySite()
    server = await asyncio.start_server(site.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    origin = f"http://127.0.0.1:{port}/"
    thread_server = server
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chrome" if sys.platform == "darwin" else "chromium",
            headless=True,
            chromium_sandbox=True,
        )
        session = DouyinSession(browser, Path("/tmp/fixture.sock"))
        try:
            yield browser, session, origin, site
        finally:
            await browser.close()
            thread_server.close()
            await thread_server.wait_closed()


def test_concurrent_platform_reads_release_real_browser_contexts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一沙箱浏览器同时完成 B 站合成路由与抖音回环补读，确认没有遗留页面。"""
    monkeypatch.setattr("finintel.auth.douyin_session.observe_seconds", lambda **_: 0.4)
    state = (
        b'{"cookies":[{"name":"SESSDATA","value":"fixture","domain":".bilibili.com",'
        b'"path":"/"}],"origins":[]}'
    )
    room = {"code": 0, "data": {"uid": "42", "room_id": "123", "live_status": 0}}

    async def resolve(_: str) -> tuple[str, ...]:
        return ("1.1.1.1",)

    async def intercept(route: OfflineRoute) -> None:
        if route.url == BILI_IDENTITY_ENDPOINT:
            await route.fulfill(json={"code": 0, "data": {"isLogin": True, "mid": 42}})
        elif route.url == ROOM_ENDPOINT + "?room_id=123":
            await route.fulfill(json=room)
        else:
            await route.abort()

    async def exercise() -> None:
        async with identity_browser() as (browser, session, origin, site):
            adapter = BrowserAdapter(browser, resolve=resolve, intercept=intercept)
            context = await browser.new_context()
            original = BrowserContext.close
            release = asyncio.Event()

            async def delayed_close(ctx: BrowserContext) -> None:
                await original(ctx)
                if ctx is not context:
                    await release.wait()

            monkeypatch.setattr(BrowserContext, "close", delayed_close)
            try:
                async with asyncio.timeout(15):
                    identity, status, profile = await asyncio.gather(
                        adapter.verify("bilibili", state),
                        adapter.bilibili_room("123", state),
                        session._visit(
                            context,
                            origin,
                            origin + "aweme/v1/web/user/profile/self/",
                            allow_home=True,
                        ),
                    )
                    assert identity is Verdict.VALID
                    assert status == room
                    assert profile is not None
                    assert profile["status_code"] == 0
                    assert site.hits == 1
            finally:
                release.set()
                await adapter.drain_reads()
                await session.page_cleanup.drain()
                await context.close()
            assert not browser.contexts

    asyncio.run(exercise())


def test_identity_visit_fetches_self_when_homepage_stays_silent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("finintel.auth.douyin_session.observe_seconds", lambda **_: 1.0)
    monkeypatch.setattr("finintel.auth.douyin_session.IDENTITY_FETCH_SECONDS", 3.0)

    async def exercise() -> None:
        async with identity_browser() as (browser, session, origin, site):
            context = await browser.new_context()
            try:
                payload = await session._visit(
                    context,
                    origin,
                    origin + "aweme/v1/web/user/profile/self/",
                    allow_home=True,
                )
            finally:
                await context.close()
            assert payload == {
                "status_code": 0,
                "user": {"uid": "123", "sec_uid": "fixture"},
            }
            assert site.hits == 1
            assert "douyin_identity stage=no_request" in caplog.text
            assert "douyin_identity stage=page_fetch" in caplog.text

    asyncio.run(exercise())


def test_identity_visit_keeps_homepage_self_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("finintel.auth.douyin_session.observe_seconds", lambda **_: 2.0)

    async def exercise() -> None:
        async with identity_browser() as (browser, session, origin, site):
            site.auto_fetch = True
            context = await browser.new_context()
            try:
                payload = await session._visit(
                    context,
                    origin,
                    origin + "aweme/v1/web/user/profile/self/",
                    allow_home=True,
                )
            finally:
                await context.close()
            assert payload is not None
            assert payload["status_code"] == 0
            assert site.hits == 1

    asyncio.run(exercise())


def test_identity_visit_finishes_a_started_response_without_a_second_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("finintel.auth.douyin_session.observe_seconds", lambda **_: 0.5)
    monkeypatch.setattr("finintel.auth.douyin_session.IDENTITY_FETCH_SECONDS", 0.8)

    async def exercise() -> None:
        async with identity_browser() as (browser, session, origin, site):
            site.body_delay = 1.1
            context = await browser.new_context()
            try:
                payload = await session._visit(
                    context, origin, origin + "aweme/v1/web/user/profile/self/", allow_home=True
                )
            finally:
                await context.close()
            assert payload == {"status_code": 0, "user": {"uid": "123", "sec_uid": "fixture"}}
            assert site.hits == 1

    asyncio.run(exercise())


def test_identity_visit_requires_official_query_for_silent_homepage(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("finintel.auth.douyin_session.observe_seconds", lambda **_: 1.0)
    monkeypatch.setattr("finintel.auth.douyin_session.IDENTITY_FETCH_SECONDS", 3.0)

    async def exercise() -> None:
        async with identity_browser() as (browser, session, origin, site):
            site.require_aid = True
            context = await browser.new_context()
            try:
                payload = await session._visit(
                    context,
                    origin,
                    origin + "aweme/v1/web/user/profile/self/",
                    allow_home=True,
                )
            finally:
                await context.close()
            assert payload is not None
            assert payload["status_code"] == 0
            assert site.hits == 1
            assert "douyin_identity stage=page_fetch" in caplog.text

    asyncio.run(exercise())


def test_identity_visit_ignores_incomplete_fetch_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("finintel.auth.douyin_session.observe_seconds", lambda **_: 1.0)
    monkeypatch.setattr("finintel.auth.douyin_session.IDENTITY_FETCH_SECONDS", 1.0)
    monkeypatch.setattr(
        "finintel.auth.douyin_session.IDENTITY_FETCH",
        '() => fetch("/aweme/v1/web/user/profile/self/",'
        ' {credentials: "same-origin", redirect: "error"})',
    )

    async def exercise() -> None:
        async with identity_browser() as (browser, session, origin, site):
            site.require_aid = True
            context = await browser.new_context()
            try:
                with pytest.raises(PollTemporary) as caught:
                    await session._visit(
                        context,
                        origin,
                        origin + "aweme/v1/web/user/profile/self/",
                        allow_home=True,
                    )
            finally:
                await context.close()
            assert caught.value.reason == "NO_RESPONSE"
            assert site.hits == 1

    asyncio.run(exercise())


def test_identity_visit_treats_unauthorized_self_as_expired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("finintel.auth.douyin_session.observe_seconds", lambda **_: 1.0)
    monkeypatch.setattr("finintel.auth.douyin_session.IDENTITY_FETCH_SECONDS", 3.0)

    async def exercise() -> None:
        async with identity_browser() as (browser, session, origin, site):
            site.status = 401
            context = await browser.new_context()
            try:
                with pytest.raises(Unauthorized):
                    await session._visit(
                        context,
                        origin,
                        origin + "aweme/v1/web/user/profile/self/",
                        allow_home=True,
                    )
            finally:
                await context.close()

    asyncio.run(exercise())
