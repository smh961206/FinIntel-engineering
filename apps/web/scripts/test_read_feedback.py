"""任务、博主和授权读取提示的跨页面沙箱验收。"""

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://feedback.invalid"


def verify(browser: Browser, bundle: Path, width: int, height: int) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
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
    task = fixtures["taskFixture"]
    task_path = "/tasks/" + task["id"]
    attempts_path = "/api/v1" + task_path + "/attempts"
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {"items": [], "accounts": [], "next_cursor": None},
        "/api/v1/tasks": {"items": [task], "next_cursor": None},
        "/api/v1" + task_path: task,
        attempts_path: {"items": [], "next_cursor": None},
    }
    # 每个资源首次读取失败，用户点击重试后返回真实结构的空列表或 fixture。
    failures = {attempts_path, "/api/v1/creators", "/api/v1/fake/credentials"}

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "feedback.invalid" or route.request.method != "GET":
            errors.append("非预期请求")
            route.abort()
        elif path in {"/creators", task_path}:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path in failures:
            route.fulfill(
                status=409,
                json={
                    "title": "测试读取失败",
                    "status": 409,
                    "code": "CONFLICT",
                    "type": "about:blank",
                    "request_id": "fixture",
                    "retryable": False,
                },
            )
        elif path in api:
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream":
            route.fulfill(status=204)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page.goto(ORIGIN + task_path)
    expect(page.get_by_text("执行记录加载失败", exact=True)).to_be_visible()
    failures.remove(attempts_path)
    page.get_by_role("button", name="重试执行记录").click()
    expect(page.get_by_text("暂无执行记录", exact=True)).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.get_by_test_id("platform-auth-trigger").click()
    auth = page.get_by_role("dialog", name="平台授权")
    expect(auth.get_by_text("平台授权状态读取失败。")).to_be_visible()
    failures.remove("/api/v1/fake/credentials")
    auth.get_by_role("button", name="重试平台授权状态").click()
    expect(auth.get_by_text("平台授权状态读取失败。")).to_have_count(0)
    auth.get_by_role("button", name="关闭").click()
    expect(auth).to_have_count(0)
    page.goto(ORIGIN + "/creators")
    retry = page.get_by_role("button", name="重试博主档案")
    expect(retry).to_be_visible()
    failures.remove("/api/v1/creators")
    retry.click()
    expect(page.get_by_text("还没有博主档案")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert not errors, errors
    context.close()
    print(width, "任务、授权及博主提示和重试通过")


if __name__ == "__main__":
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [(390, 844), (1440, 900)]:
                verify(browser, bundle, width, height)
        finally:
            browser.close()
