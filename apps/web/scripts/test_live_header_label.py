"""合成数据下检查直播详情页头两个入口的命名与响应式布局。"""

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Route, expect, sync_playwright
from test_web_optimizations import fixture_state

WEB = Path(__file__).resolve().parents[1]
BUNDLE = Path(os.environ.get("FININTEL_UI_BUNDLE", WEB / "dist")).resolve()
SHOTS = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None
LABEL = "AI 处理进度"
ORIGIN = "https://live-label.invalid"

state = fixture_state()
fixtures = state["fixtures"]
session = {
    **state["sessions"][0],
    "stage_health": [
        {
            "kind": "live_segment.asr",
            "stage": "直播转写",
            "pending": 1,
            "running": 0,
            "failures": 0,
            "unrecovered_failures": 0,
            "reconciling": 0,
            "retries": 0,
            "last_at": "2026-12-17T00:00:00Z",
            "last_task_id": state["tasks"][0]["id"],
            "state": "SUCCESS",
            "last_error": None,
            "issues": [],
        }
    ],
    "reconnect_attempt": 1,
}
PATH = "/live/" + session["id"]
DETAIL = "/api/v1/live-sessions/" + session["id"]
CONTENT = "/api/v1/contents/" + session["content_id"]
EMPTY = {"items": [], "next_cursor": None, "total_count": 0}
API = {
    "/api/v1/session": fixtures["sessionFixture"],
    "/api/v1/health": fixtures["healthFixture"],
    "/api/v1/snapshot": fixtures["snapshotFixture"],
    "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
    "/api/v1/auth-sessions/verification": None,
    "/api/v1/creators": {**EMPTY, "accounts": []},
    "/api/v1/live-monitors": {"items": []},
    "/api/v1/live-sessions": EMPTY,
    DETAIL: session,
    DETAIL + "/playback": {"session_id": session["id"], "items": []},
    CONTENT + "/transcript": {"items": [], "next_cursor": None},
    **CONFIG_STATUS_API,
}


def verify(browser, width: int, height: int, errors: list[str]) -> None:
    page = browser.new_page(
        viewport={"width": width, "height": height},
        reduced_motion="reduce",
        service_workers="block",
    )

    def intercept(route: Route) -> None:
        url = urlsplit(route.request.url)
        asset = (BUNDLE / url.path.lstrip("/")).resolve()
        if url.netloc != "live-label.invalid" or route.request.method != "GET":
            route.abort()
        elif url.path == PATH:
            route.fulfill(path=BUNDLE / "index.html")
        elif url.path.startswith("/assets/") and asset.is_relative_to(BUNDLE):
            route.fulfill(path=asset)
        elif url.path in API:
            route.fulfill(json=API[url.path])
        elif url.path in (
            "/api/v1/stream",
            CONTENT + "/timeline",
            CONTENT + "/live-summary",
            "/favicon.ico",
            "/favicon.svg",
        ):
            route.fulfill(status=204)
        else:
            errors.append(f"{width} 非预期请求 {url.path}")
            route.abort()

    page.route("**/*", intercept)
    page.on("pageerror", lambda error: errors.append(f"{width} {error}"))
    page.goto(ORIGIN + PATH)
    diagnostic = page.get_by_role("button", name="录制诊断", exact=True)
    processing = page.get_by_role("button", name=LABEL, exact=True)
    expect(diagnostic).to_be_visible()
    expect(processing).to_be_visible()
    expect(processing).to_have_attribute(
        "title", "本场 AI 处理进行中，查看进度和覆盖率"
    )
    label_box = processing.get_by_text(LABEL, exact=True).bounding_box()
    processing_box = processing.bounding_box()
    diagnostic_box = diagnostic.bounding_box()
    assert label_box and processing_box and diagnostic_box
    if processing_box["width"] > 33:
        assert label_box["width"] >= 70, (width, label_box)
        assert processing_box["height"] == diagnostic_box["height"] == 36
    else:
        assert processing_box["width"] == diagnostic_box["width"] == 32, (
            width,
            processing_box,
            diagnostic_box,
        )
        assert label_box["width"] <= 2, (width, label_box)
    geometry = page.evaluate("""() => {
      const header = document.querySelector('header.detail-header');
      const buttons = [...header.querySelectorAll('button')]
        .map(b => ({name: b.getAttribute('aria-label') || b.innerText.trim(), ...b.getBoundingClientRect().toJSON()}))
        .filter(b => b.width > 0);
      return {
        pageOverflow: document.documentElement.scrollWidth - innerWidth,
        headerOverflow: header.scrollWidth - header.clientWidth,
        buttons,
      };
    }""")
    assert geometry["pageOverflow"] <= 0, (width, geometry)
    assert geometry["headerOverflow"] <= 1, (width, geometry)
    for item in geometry["buttons"]:
        assert item["left"] >= -0.5 and item["right"] <= width + 0.5, (width, item)
    for left, right in zip(geometry["buttons"], geometry["buttons"][1:]):
        if abs(left["y"] - right["y"]) < 5:
            assert left["right"] <= right["left"] + 1, (width, left, right)
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(SHOTS / f"live-header-{width}.png"),
            clip={"x": 0, "y": 0, "width": width, "height": min(height, 330)},
        )
    processing.click()
    dialog = page.get_by_role("dialog", name=LABEL, exact=True)
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("按业务阶段查看本场 AI 处理状态")
    page.keyboard.press("Escape")
    expect(processing).to_be_focused()
    diagnostic.click()
    expect(page.get_by_role("dialog", name="录制诊断", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(diagnostic).to_be_focused()
    print(f"{width}×{height} 入口命名、弹窗与页头布局通过")
    page.close()


if __name__ == "__main__":
    require_local_browser()
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for size in (
                (1440, 900),
                (1024, 800),
                (768, 1024),
                (640, 900),
                (544, 900),
                (513, 900),
                (512, 900),
                (390, 844),
                (320, 640),
            ):
                verify(browser, *size, errors)
        finally:
            browser.close()
    assert not errors, errors
