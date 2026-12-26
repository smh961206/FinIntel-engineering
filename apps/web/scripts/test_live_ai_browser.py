"""使用本地构建和合成响应检查直播自动处理的两个入口及窄屏布局。"""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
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
    routes = {
        "/session": FIXTURES["sessionFixture"],
        "/health": FIXTURES["healthFixture"],
        "/snapshot": FIXTURES["snapshotFixture"],
        "/fake/credentials": FIXTURES["credentialPageFixture"],
        "/auth-sessions/verification": None,
        "/external-services": FIXTURES["externalServicesFixture"],
        "/external-services/deepseek-credential": FIXTURES["deepSeekCredentialFixture"],
        "/external-services/financial-credentials": FIXTURES["financialCredentialsFixture"],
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
    }

    def handle(route: Route) -> None:
        url = urlsplit(route.request.url)
        if url.hostname != "live-policy.invalid":
            route.abort()
        elif url.path.startswith("/api/v1/"):
            path = url.path.removeprefix("/api/v1")
            if path.endswith("/live-ai"):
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

    page.goto(ORIGIN + PROFILE)
    expect(page.get_by_text("尚未绑定平台账号")).to_be_visible()
    expect(panel).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(ORIGIN + "/settings/live-ai")
    expect(page).to_have_url(ORIGIN + "/settings/providers")
    expect(page.get_by_role("link", name="直播自动处理")).to_have_count(0)
    assert not errors, errors
    page.close()
    print(f"{width}×{height} 博主详情、旧入口跳转及布局通过")


if __name__ == "__main__":
    require_local_browser()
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
