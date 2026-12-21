"""使用本地构建和合成响应检查直播自动处理的两个入口及窄屏布局。"""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
BUNDLE = Path(os.environ.get("FININTEL_UI_BUNDLE", WEB / "dist")).resolve()
FIXTURES = json.loads(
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
CREATOR = "00000000-0000-4000-8000-000000000021"
PROFILE = "/creators/" + CREATOR
ORIGIN = "https://live-policy.invalid"


def verify(browser: Browser, width: int, height: int, *, dark: bool = False) -> None:
    page = browser.new_page(
        viewport={"width": width, "height": height},
        service_workers="block",
        color_scheme="dark" if dark else "light",
    )
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    policy = {
        "revision": 1,
        "settings": {
            "asr": True,
            "reading": True,
            "correction": False,
            "timeline": False,
            "summary": False,
            "session_cny": "2",
            "day_cny": "10",
            "month_cny": "100",
        },
    }
    personal = {"revision": 0, "global_policy": policy, "custom": None}
    routes = {
        "/session": FIXTURES["sessionFixture"],
        "/health": FIXTURES["healthFixture"],
        "/snapshot": FIXTURES["snapshotFixture"],
        "/fake/credentials": FIXTURES["credentialPageFixture"],
        "/auth-sessions/verification": None,
        PROFILE: {
            "id": CREATOR,
            "name": "海风",
            "active": True,
            "live_platform": None,
            "revision": 1,
            "created_at": "2026-12-15T00:00:00Z",
            "delete_blocker": None,
        },
        PROFILE + "/accounts": {"items": [], "next_cursor": None},
        PROFILE + "/live-ai": personal,
        "/settings/live-ai": policy,
    }

    def handle(route: Route) -> None:
        url = urlsplit(route.request.url)
        if url.hostname != "live-policy.invalid":
            route.abort()
        elif url.path.startswith("/api/v1/"):
            path = url.path.removeprefix("/api/v1")
            if route.request.method == "PUT":
                payload = route.request.post_data_json
                if path == PROFILE + "/live-ai":
                    personal.update(
                        revision=personal["revision"] + 1, custom=payload["custom"]
                    )
                elif path == "/settings/live-ai":
                    policy.update(revision=policy["revision"] + 1, settings=payload)
                else:
                    errors.append(path)
            route.fulfill(
                content_type="application/json",
                body=json.dumps(routes.get(path, {"items": []})),
            )
        elif url.path.startswith("/assets/"):
            route.fulfill(path=BUNDLE / url.path[1:])
        else:
            route.fulfill(path=BUNDLE / "index.html")

    page.route("**/*", handle)
    panel = page.get_by_role("region", name="直播自动处理")

    def check_layout(view: str) -> None:
        expect(panel).to_have_count(1)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert panel.evaluate(
            "e => e.scrollWidth <= e.clientWidth && e.getBoundingClientRect().right <= innerWidth"
        )
        assert panel.get_by_role("switch").evaluate_all(
            "rows => rows.every(row => row.clientHeight <= 40 && row.scrollWidth <= row.clientWidth)"
        ), (view, width)
        if directory := os.environ.get("FININTEL_UI_SCREENSHOTS"):
            page.mouse.move(1, 1)
            suffix = "-dark" if dark else ""
            page.screenshot(
                path=Path(directory) / f"{view}-{width}{suffix}.png",
                animations="disabled",
            )

    page.goto(ORIGIN + PROFILE)
    expect(panel.get_by_text("单日 ¥10")).to_be_visible()
    accounts = page.get_by_role("region", name="平台账号")
    expect(accounts.get_by_text("尚未绑定平台账号")).to_be_visible()
    title = panel.get_by_role("heading", name="直播自动处理")
    account_title = accounts.get_by_role("heading", name="平台账号")
    assert title.bounding_box()["x"] == account_title.bounding_box()["x"]
    assert (
        panel.locator("fieldset").bounding_box()["x"]
        == accounts.get_by_role("group", name="添加平台账号").bounding_box()["x"]
    )
    help_button = panel.get_by_role("button", name="直播自动处理说明")
    help_button.focus()
    hint = panel.get_by_role("tooltip")
    expect(hint).to_be_visible()
    assert hint.evaluate(
        "el => el.getBoundingClientRect().left >= 0 && el.getBoundingClientRect().right <= innerWidth"
    )
    page.keyboard.press("Escape")
    expect(hint).not_to_be_visible()
    help_button.blur()
    check_layout("inherit")
    panel.get_by_role("button", name="独立配置").click()
    topics = panel.get_by_role("switch", name="自动实时主题时间轴")
    summary = panel.get_by_role("switch", name="自动下播整场总结")
    summary.click()
    reserve = panel.get_by_label("下播预留（元）")
    expect(reserve).to_have_value("0")
    reserve.fill("2")
    expect(panel.get_by_role("button", name="保存自动处理")).to_be_disabled()
    reserve.fill("0.50")
    expect(topics).not_to_be_checked()
    topics.click()
    panel.get_by_label("单日预算").fill("5")
    check_layout("independent")
    panel.get_by_role("button", name="保存自动处理").click()
    expect(panel.get_by_text("设置已保存")).to_be_visible()
    panel.get_by_role("link", name="全局设置").click()
    expect(panel.get_by_label("单日预算")).to_have_value("10")
    expect(topics).not_to_be_checked()
    expect(summary).not_to_be_checked()
    panel.get_by_label("单日预算").fill("20")
    check_layout("global")
    if width == 1440:
        page.keyboard.press("Meta+s")
    elif width == 768:
        page.keyboard.press("Control+s")
    else:
        panel.get_by_role("button", name="保存全局设置").click()
    expect(panel.get_by_text("设置已保存")).to_be_visible()
    page.goto(ORIGIN + PROFILE)
    expect(panel.get_by_label("单日预算")).to_have_value("5")
    expect(topics).to_be_checked()
    expect(summary).to_be_checked()
    expect(reserve).to_have_value("0.50")
    panel.get_by_role("button", name="继承全局").click()
    expect(panel.get_by_text("单日 ¥20")).to_be_visible()
    panel.get_by_role("button", name="保存自动处理").click()
    expect(panel.get_by_text("设置已保存")).to_be_visible()
    assert personal["custom"] is None
    assert not errors, errors
    page.close()
    print(f"{width}×{height} 全局设置、独立配置、恢复继承及布局通过")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in [(1440, 900), (768, 1024), (390, 844), (320, 640)]:
                verify(browser, width, height)
            verify(browser, 1190, 860, dark=True)
        finally:
            browser.close()
