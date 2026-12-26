"""M1-09 仅用静态包与合成响应验收通知、键盘及窄屏。"""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://notifications.invalid"
ID = "10101010-0000-4000-8000-000000000001"


def verify(browser: Browser, bundle: Path, width: int, height: int) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
        color_scheme="dark" if width in (320, 820) else "light",
        reduced_motion="reduce",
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
    latest = datetime.now(UTC).isoformat()
    notice = {
        "id": ID,
        "title": "直播监控恢复前需确认身份",
        "body": "合成测试说明" * 16 + "A" * 100,
        "target": "auth",
        "reason": "AUTH_VERIFY",
        "object_id": None,
        "platform": "douyin",
        "severity": "critical",
        "created_at": latest,
        "last_seen_at": latest,
        "occurrences": 2,
        "resolved_at": None,
        "resolution": None,
        "revision": 1,
        "read_at": None,
    }
    health = {
        "checked_at": latest,
        "status": "attention",
        "active": 1,
        "critical": 1,
        "unread": 1,
    }
    api = {
        **CONFIG_STATUS_API,
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/notifications": {"total": 1, "items": [notice], "next_cursor": None},
        "/api/v1/notifications/health": health,
        "/api/v1/notifications/" + ID: notice,
    }

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "notifications.invalid":
            errors.append("非本地请求")
            route.abort()
        elif (
            path == "/api/v1/notifications/" + ID + "/read"
            and route.request.method == "POST"
        ):
            notice.update(read_at=latest, revision=2)
            health["unread"] = 0
            route.fulfill(json={"ok": True})
        elif route.request.method != "GET":
            errors.append("非预期写入")
            route.abort()
        elif path in {"/contents", "/notifications"}:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path in api:
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream":
            route.fulfill(status=204)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page.goto(ORIGIN + "/contents")
    bell = page.get_by_role("link", name="通知中心，1 条未读")
    bell.focus()
    page.keyboard.press("Enter")
    title = page.get_by_role("button", name=str(notice["title"]))
    expect(title).to_be_visible()
    title.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog")).to_contain_text(str(notice["body"]))
    page.keyboard.press("Escape")
    expect(title).to_be_focused()
    page.get_by_role("button", name="标为已读").click()
    expect(page.get_by_role("link", name="通知中心，0 条未读")).to_be_visible()
    expect(page.get_by_text("1 条未解除", exact=True)).to_be_visible()
    # 静态包可能是正在发布的只读快照，证据只写入验收命令指定的目录。
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(path=Path(output) / f"notifications-{width}.png")
    overflow = page.evaluate("""() => {
      const boxes = [document.documentElement,document.querySelector('header'),
        document.querySelector('main'),document.querySelector('article')];
      const actions = [...document.querySelectorAll('header button, header a, article a, article button')];
      return [
        ...boxes.filter(el=>el && el.scrollWidth>el.clientWidth+1),
        ...actions.filter(el=>el.getBoundingClientRect().right>innerWidth+1)
      ].map(el => [el.tagName, el.getAttribute('aria-label'), el.clientWidth, el.scrollWidth]);
    }""")
    assert not overflow, (width, overflow)
    assert not errors, errors
    context.close()
    print(width, "通知跳转、键盘与焦点、已读独立、窄屏通过")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [(320, 640), (390, 844), (820, 630), (1440, 900)]:
                verify(browser, Path(sys.argv[1]).resolve(), width, height)
        finally:
            browser.close()
