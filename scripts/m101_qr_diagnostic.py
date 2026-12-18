"""M1-01 临时 Collector 内运行。默认只用合成响应，真实单次模式须单独授权。"""

import asyncio
import json
import sys
from pathlib import Path

from m101_platform_fixture import QR_HTML, qr_fixture, resolve_fixture
from m101_sandbox import check
from playwright.async_api import Browser, Error, Frame, Request, Response, async_playwright

from finintel.auth.browser import BrowserAdapter, OfflineRoute
from finintel.auth.douyin_scan import LOGIN, PREFIX, QR, DouyinScan
from finintel.auth.gateway import permitted


class StopProbe(Exception):
    """首张重绘图通过后立即结束，不等待扫码。"""


async def probe(browser: Browser, case: str) -> str:
    loads = 0

    async def fixture(route: OfflineRoute) -> None:
        nonlocal loads
        if route.url == LOGIN:
            loads += 1
            html = {
                "alt_label": QR_HTML.replace("aria-label", "alt"),
                "login_button": QR_HTML.replace(
                    'addEventListener("DOMContentLoaded", refresh);',
                    "",
                ).replace(
                    "<body>",
                    '<body><span hidden>登录</span><button onclick="refresh()">登录</button>',
                ),
                "login_challenge": '<button onclick="this.remove()">登录</button><p>请拖动滑块</p>',
                "frame_attached": "<iframe hidden></iframe>",
                "child_ok": '<iframe src="/user/test"></iframe>',
                "child_denied": '<iframe src="/user/test"></iframe>',
                "detached": "<body><iframe hidden></iframe>"
                "<script>document.querySelector('iframe').remove()</script>" + QR_HTML,
                "same_url": "<script>history.replaceState({},'', '/')</script>" + QR_HTML,
                "repeat": "<script>history.replaceState({},'', '/');"
                "history.replaceState({},'', '/')</script>" + QR_HTML,
                "after_request": QR_HTML.replace(
                    "const {data}", "history.replaceState({}, '', '/'); const {data}"
                ),
                "navigation": "<script>history.replaceState({},'', '?test')</script>",
                "multiple_candidates": '<img aria-label="二维码">' * 2,
                "slider": "<p>请拖动滑块完成验证</p>"
                + QR_HTML.replace("replaceChildren", "append"),
                "challenge": "<p>请完成下列验证</p>",
            }.get(case, QR_HTML)
            if (case in {"reload", "twice", "reload_challenge"} and loads == 1) or (
                case == "twice" and loads == 2
            ):
                html = "<script>setTimeout(()=>location.reload(),100)</script>"
            elif case == "reload_challenge":
                html = "<p>请完成下列验证</p>" + QR_HTML.replace("replaceChildren", "append")
            if case.startswith("blocked_"):
                action = {
                    "blocked_removed": "f.remove();setTimeout(refresh,150)",
                    "blocked_transient": "f.remove();setTimeout(()=>{"
                    "const g=document.createElement('iframe');document.body.append(g);"
                    "g.remove();setTimeout(refresh,150)},150)",
                    "blocked_twice": "f.remove();setTimeout(()=>{"
                    "const g=document.createElement('iframe');g.hidden=true;"
                    "document.body.append(g);g.src='https://example.invalid/blocked';"
                    "setTimeout(()=>{g.remove();setTimeout(refresh,150)},500)},150)",
                    "blocked_qr": "refresh()",
                    "blocked_stays": "",
                    "blocked_again": "f.remove();document.body.append("
                    "document.createElement('iframe'))",
                    "blocked_challenge": "f.remove();document.body.textContent='请完成下列验证'",
                }[case]
                html = QR_HTML.replace(
                    'addEventListener("DOMContentLoaded", refresh);',
                    """
                    history.replaceState({},'', '/');
                    addEventListener("DOMContentLoaded", () => {
                        const f = document.createElement("iframe");
                        f.hidden = true;
                        document.body.append(f);
                        f.src = 'https://example.invalid/blocked';
                        setTimeout(() => {"""
                    + action
                    + """}, 500);
                    });
                """,
                )
            if case == "prefixed":
                html = html.replace("'data:image/png;base64,' + ", "")
            mime = "text/plain" if case == "document_response" else "text/html"
            await route.fulfill(body=html, content_type=mime + "; charset=utf-8")
        elif route.url == LOGIN + "user/test" and case == "child_ok":
            await route.fulfill(body="<p>fixture</p>", content_type="text/html")
        elif route.url == QR:
            value = (PREFIX if case == "prefixed" else "") + qr_fixture()
            if case == "response_format":
                await route.fulfill(json={"message": "error", "data": {"qrcode": value}})
            else:
                await route.fulfill(json={"message": "success", "data": {"qrcode": value}})
        else:
            await route.abort()

    def stop(image: bytes | None) -> None:
        if image:
            raise StopProbe

    def observe(response: Response) -> None:
        if response.request.resource_type == "document" and response.frame != page.main_frame:
            record("child_200" if response.status == 200 else "child_other")
            if response.request in children:
                children[response.request]["response"] = (
                    "http_200" if response.status == 200 else "other"
                )
            return
        path = response.url.split("?")[0]
        if path == LOGIN and response.request.resource_type == "document":
            flags["main_http"] = response.status
        if path == QR:
            flags["qr_http"] = response.status

    flags: dict[str, object] = {}
    if case == "live":
        adapter = BrowserAdapter(
            browser, resolve=None, intercept=Path("/run/finintel-egress/egress.sock")
        )
    else:
        adapter = BrowserAdapter(browser, resolve=resolve_fixture, intercept=fixture)
    async with adapter.context("douyin") as ctx:
        page = await ctx.new_page()
        locations: list[str] = []
        documents = 0
        frames: list[str] = []
        children: dict[Request, dict[str, str]] = {}

        def record(event: str) -> None:
            if len(frames) < 8:
                frames.append(event)

        def navigation(frame: Frame) -> None:
            if frame != page.main_frame:
                record("blank" if frame.url in ("", "about:blank") else "nonblank")
            elif len(locations) < 6:
                if frame.url == LOGIN:
                    locations.append("root")
                elif frame.url.startswith((LOGIN + "?", LOGIN + "#")):
                    locations.append("query_or_fragment")
                else:
                    locations.append("other")

        def requested(request: Request) -> None:
            nonlocal documents
            if request.resource_type == "document":
                documents += 1
                if request.frame != page.main_frame:
                    origin = "same_origin" if request.url.startswith(LOGIN) else "other_origin"
                    record(origin)
                    if len(children) < 8:
                        eligible = (
                            request.method == "GET"
                            and not request.redirected_from
                            and permitted("douyin", request.url)
                        )
                        children[request] = {
                            "origin": origin,
                            "policy": "eligible" if eligible else "denied",
                            "response": "unobserved",
                            "completion": "unobserved",
                        }

        def failed(request: Request) -> None:
            if request.resource_type == "document" and request.frame != page.main_frame:
                record("child_failed")
                if request in children:
                    children[request]["completion"] = "failed"

        def finished(request: Request) -> None:
            if request in children:
                children[request]["completion"] = "finished"

        page.on("requestfinished", finished)
        page.on("requestfailed", failed)
        page.on("frameattached", lambda *_: record("attached"))
        page.on("framedetached", lambda *_: record("detached"))
        page.on("framenavigated", navigation)
        page.on("request", requested)
        page.on("response", observe)
        scan = DouyinScan(page, stop)
        try:
            async with asyncio.timeout(25):
                await scan.run(browser)
            raise RuntimeError
        except StopProbe:
            outcome = "matched"
        except (Error, OSError, TimeoutError):
            outcome = scan.first_failure or "unclassified"
        if page.url != LOGIN:
            flags["main_location"] = (
                "query_or_fragment" if page.url.startswith((LOGIN + "?", LOGIN + "#")) else "other"
            )
        if len(page.frames) > 1:
            flags["frame_kind"] = (
                "blank" if page.frames[1].url in ("", "about:blank") else "nonblank"
            )
        if case in {"child_ok", "child_denied"}:
            await page.wait_for_load_state("load", timeout=2000)
            (child,) = children.values()
            assert child["policy"] == "eligible"
            assert child["response"] == ("http_200" if case == "child_ok" else "unobserved")
            assert child["completion"] == ("finished" if case == "child_ok" else "failed")
            assert ("child_200" in frames) == (case == "child_ok")
            assert ("child_failed" in frames) == (case == "child_denied")
        if case == "login_challenge":
            assert await page.get_by_role("button", name="登录").count() == 1
            assert scan.request is None
        if case == "blocked_twice":
            assert len(children) == 2
            assert all(item["completion"] == "failed" for item in children.values())
            assert len(page.frames) == 1
        if case == "blocked_transient":
            assert scan.attachments == 2
            assert not scan.invalid
        if case in {"blocked_removed", "blocked_transient"}:
            assert len(children) == 1
            assert list(children.values()) == [
                {
                    "origin": "other_origin",
                    "policy": "denied",
                    "response": "unobserved",
                    "completion": "failed",
                }
            ]
        if case in {"detached", "blocked_removed"}:
            assert "detached" in frames
            assert len(page.frames) == 1
        flags.update(
            result=outcome,
            navigation=locations,
            documents=documents,
            frame_events=frames.copy(),
            child_documents=list(children.values()),
            qr_requested=scan.request is not None,
            child_frame=len(page.frames) > 1,
            redrawn=scan.expected is not None,
        )
    assert not browser.contexts
    print(json.dumps(flags), flush=True)
    return outcome


async def main() -> int:
    if sys.argv[1:] not in ([], ["--live-once"]):
        return 1
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chromium", chromium_sandbox=True)
        try:
            warm = await browser.new_page(offline=True)
            await warm.goto("about:blank")
            check()
            await warm.close()
            if sys.argv[1:]:
                return 0 if await probe(browser, "live") == "matched" else 2
            for case, expected in {
                "alt_label": "matched",
                "login_button": "matched",
                "login_challenge": "challenge",
                "blocked_removed": "matched",
                "blocked_twice": "matched",
                "blocked_transient": "matched",
                "blocked_qr": "frame_attached",
                "blocked_stays": "frame_attached",
                "blocked_again": "frame_attached",
                "blocked_challenge": "challenge",
                "frame_attached": "frame_attached",
                "detached": "frame_attached",
                "child_ok": "frame_attached",
                "child_denied": "frame_attached",
                "same_url": "matched",
                "reload": "matched",
                "twice": "document_request",
                "reload_challenge": "challenge",
                "after_request": "navigation",
                "repeat": "navigation",
                "navigation": "navigation",
                "document_response": "document_response",
                "multiple_candidates": "multiple_candidates",
                "slider": "challenge",
                "challenge": "challenge",
                "response_format": "response_format",
                "raw": "matched",
                "prefixed": "matched",
            }.items():
                assert await probe(browser, case) == expected
            return 0
        finally:
            await browser.close()


if __name__ == "__main__":
    try:
        result = asyncio.run(main())
    except Exception:
        sys.exit("诊断未完成")
    sys.exit(result)
