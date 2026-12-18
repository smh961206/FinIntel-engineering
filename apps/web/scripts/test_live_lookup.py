"""本地 Chromium 实测工作台跨页定位。所有响应由测试拦截，无服务器。"""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://lookup.invalid"


def key(index: int) -> str:
    return str(UUID(int=index, version=4))


def line(index: int) -> dict[str, object]:
    return dict(
        id=key(100 + index),
        anchor_id=key(200 + index),
        raw_version_id=key(300 + index),
        corrected_version_id=None,
        part_no=1,
        sequence_no=index,
        start_ms=index * 1000,
        end_ms=index * 1000 + 1000,
        precision="SEGMENT",
        text=f"离线分片 {index}",
    )


def verify(browser: Browser, bundle: Path, stop: bool) -> None:
    context = browser.new_context(service_workers="block", viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    fixtures = json.loads(
        subprocess.check_output(
            [
                "node",
                "--experimental-strip-types",
                "-e",
                'import("./src/test/fixtures.ts").then(x=>console.log(JSON.stringify(x)))',
            ],
            cwd=WEB,
        )
    )
    session = dict(
        id=key(1),
        content_id=key(2),
        creator_id=key(3),
        platform="bilibili",
        platform_state="LIVE",
        session_state="ACTIVE",
        recording_state="RECORDING",
        ai_state="RUNNING",
        started_at=None,
        ended_at=None,
        recorded_ms=90000,
        lag_ms=None,
        revision=1,
        detected_at="2026-12-17T00:00:00Z",
    )
    entry = dict(
        entry_key=key(4),
        position=0,
        heading="跨页主题",
        summary="合成测试",
        state="OPEN",
        part_no=1,
        start_ms=51000,
        end_ms=52000,
        anchor_ids=[key(251)],
    )
    content = f"/api/v1/contents/{key(2)}"
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        f"/api/v1/live-sessions/{key(1)}": session,
        content + "/timeline": dict(
            content_id=key(2), version_id=key(5), entries=[entry], missing_ranges=[]
        ),
    }
    calls: list[int] = []
    pending: list[Route] = []

    def respond(route: Route, n: int) -> None:
        route.fulfill(
            json={
                "items": [line(i) for i in range(n, n + 25)],
                "next_cursor": str(n + 25),
            }
        )

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "lookup.invalid" or route.request.method != "GET":
            errors.append("非预期请求")
            route.abort()
        elif path == f"/live/{key(1)}":
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (bundle / path[1:]).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path in api:
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream":
            route.fulfill(status=204)
        elif path == content + "/transcript":
            n = int(parse_qs(parsed.query).get("cursor", ["0"])[0])
            calls.append(n)
            if stop and n == 50:
                pending.append(route)
            else:
                respond(route, n)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page.goto(f"{ORIGIN}/live/{key(1)}")
    page.get_by_text("跨页主题", exact=True).click()
    pane = page.get_by_label("逐字稿分片", exact=True)
    pane.evaluate("node => node.scrollTop = 72")
    target = page.get_by_text("离线分片 51", exact=True)
    selected = pane.locator('article[aria-current="true"]')
    lookup = page.get_by_role("button", name="跨页查找引用")
    if stop:
        with page.expect_request("**/transcript?*cursor=50*"):
            lookup.click()
        page.get_by_role("button", name="停止查找").click()
        expect(page.get_by_text("已停止查找。", exact=True)).to_be_visible()
        before = pane.evaluate("node => node.scrollTop")
        assert before > 0
        respond(pending.pop(), 50)
        expect(target).to_be_attached()
        expect(selected).to_have_count(0)
        assert before == pane.evaluate("node => node.scrollTop")
    else:
        lookup.click()
        expect(selected).to_contain_text("离线分片 51")
        expect(target).to_be_in_viewport()
        assert pane.evaluate("node => node.scrollTop") > 72
    assert calls == [0, 25, 50], calls
    assert not errors, errors
    context.close()
    print("通过：停止后迟到响应不抢位置" if stop else "通过：跨两页定位且命中实际可见")


if __name__ == "__main__":
    with TemporaryDirectory() as folder, sync_playwright() as playwright:
        root = Path(folder).resolve()
        subprocess.run(
            [
                "node_modules/.bin/vite",
                "build",
                "--outDir",
                str(root),
                "--logLevel",
                "error",
            ],
            cwd=WEB,
            check=True,
        )
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True, headless=True)
        try:
            for stopped in (False, True):
                verify(browser, root, stopped)
        finally:
            browser.close()
