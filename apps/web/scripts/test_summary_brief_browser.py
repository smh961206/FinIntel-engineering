"""下播速报在正式总结发布前后的桌面与手机浏览器回归。"""

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://summary-brief.invalid"


def verify(browser: Browser, bundle: Path, width: int, height: int) -> None:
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
    session_id = "00000000-0000-4000-8000-000000000122"
    content_id = "00000000-0000-4000-8000-000000000123"
    session = {
        "id": session_id,
        "content_id": content_id,
        "creator_id": "00000000-0000-4000-8000-000000000021",
        "platform": "bilibili",
        "platform_state": "OFFLINE",
        "session_state": "CLOSED",
        "recording_state": "STOPPED",
        "recording_stop_reason": "STREAM_ENDED",
        "ai_state": "RUNNING",
        "started_at": "2026-12-24T00:00:00Z",
        "ended_at": "2026-12-24T01:04:02Z",
        "recorded_ms": 3_842_000,
        "lag_ms": None,
        "revision": 1,
        "detected_at": "2026-12-24T00:00:00Z",
        "analysis_progress": {
            "audio_bps": 10000,
            "transcript_bps": 10000,
            "correction_bps": 10000,
            "timeline_bps": 9999,
            "summary_state": "PROCESSING",
            "summary_message": "正在生成分章和整场总结…",
            "task_id": None,
        },
    }
    timeline = {
        "version_id": "00000000-0000-4000-8000-000000000124",
        "content_id": content_id,
        "entries": [
            {
                "entry_key": "first",
                "position": 0,
                "heading": "早盘主线",
                "summary": "银行板块率先走强，随后跟随成交量观察延续性。",
                "state": "CLOSED",
                "part_no": 1,
                "start_ms": 65_000,
                "end_ms": 245_000,
                "anchor_ids": [],
            },
            {
                "entry_key": "second",
                "position": 1,
                "heading": "尾盘风险",
                "summary": "尾盘需留意冲高回落与量能变化。",
                "state": "CLOSED",
                "part_no": 2,
                "start_ms": 3_725_000,
                "end_ms": 3_842_000,
                "anchor_ids": [],
            },
        ],
        "missing_ranges": [],
    }
    final = {
        "session_id": session_id,
        "content_id": content_id,
        "version": "formal-v1",
        "partial": False,
        "simulated": False,
        "title": "正式整场总结",
        "brief": {"heading": "核心摘要", "text": "正式稿已发布。", "anchor_ids": []},
        "sections": [],
        "citations": [],
        "gaps": [],
        "transcribed_bps": 10000,
        "limitations": [],
    }
    state = {"final": False}
    live_path = "/live/" + session_id
    content_path = "/api/v1/contents/" + content_id
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {"items": [], "accounts": [], "next_cursor": None},
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/live-sessions": {"items": [], "next_cursor": None},
        "/api/v1/live-sessions/" + session_id: session,
        "/api/v1/live-sessions/" + session_id + "/playback": {
            "session_id": session_id,
            "items": [],
        },
        content_path + "/transcript": {"items": [], "next_cursor": None},
        content_path + "/timeline": timeline,
        **CONFIG_STATUS_API,
    }
    errors: list[str] = []

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "summary-brief.invalid" or route.request.method != "GET":
            errors.append(route.request.method + " " + path)
            route.abort()
        elif path == live_path:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path == content_path + "/live-summary":
            if state["final"]:
                route.fulfill(json=final)
            else:
                route.fulfill(status=204)
        elif path == "/api/v1/stream":
            route.fulfill(status=204)
        elif path in api:
            route.fulfill(json=api[path])
        else:
            errors.append(path)
            route.abort()

    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(8000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    context.route("**/*", intercept)
    page.goto(ORIGIN + live_path)
    page.get_by_role("button", name="总结", exact=True).click()
    brief = page.get_by_role("article", name="下播速报")
    expect(brief).to_be_visible()
    expect(brief.get_by_text("已通过校验的实时主题", exact=False)).to_be_visible()
    expect(brief.get_by_text("已处理至 01:04:02", exact=False)).to_be_visible()
    expect(brief.get_by_text("会自动替换本页", exact=False)).to_be_visible()
    headings = brief.locator("h3").all_inner_texts()
    assert headings == ["早盘主线", "尾盘风险"], headings
    expect(page.get_by_role("heading", name="正在生成下播整场总结")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")

    state["final"] = True
    expect(page.get_by_role("heading", name="正式整场总结")).to_be_visible(timeout=8000)
    expect(page.get_by_role("article", name="下播速报")).to_have_count(0)
    assert not errors, errors
    context.close()
    print(width, "下播速报与正式稿替换通过")


if __name__ == "__main__":
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [(390, 844), (1440, 900)]:
                verify(browser, bundle, width, height)
        finally:
            browser.close()
