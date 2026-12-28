"""ADR-320 只读进度弹窗。Chrome 只能读取本机构建与下列合成响应。"""

import json
from urllib.parse import parse_qs, urlsplit

from browser_preflight import require_local_browser
from playwright.sync_api import Browser, Route, expect, sync_playwright
from test_live_ai_browser import BUNDLE, CREATOR, FIXTURES, ORIGIN, key

LIVE = "/live-sessions/" + key(1)
AT = "2026-12-17T00:00:00Z"
COUNTS = dict.fromkeys(
    [
        "completed",
        "cancelled",
        "checking",
        "executions",
        "replaced",
        "registering",
        "queued",
        "dependency",
        "retrying",
        "auth",
        "budget",
        "other",
    ],
    0,
)
RESULT = {
    "duration_ms": 4800000,
    "audio_ms": 4800000,
    "text_ms": 4800000,
    "asr_until_ms": 4800000,
    "correct_until_ms": 4760000,
    "correct_gap_end_ms": 4780000,
    "layout_until_ms": 4560000,
    "topics_until_ms": 4200000,
    "recognized": 120,
    "audio_pieces": 120,
    "text_pieces": 120,
    "corrected": 118,
    "proposals": 13,
    "proposal_samples": 118,
    "accepted": 0,
    "edit_samples": 118,
    "unchanged": 118,
    "sentences": None,
    "paragraphs": None,
    "paragraph_breaks": 14,
    "sentence_breaks": 37,
    "layout_total": 20,
    "layout_windows": 19,
    "topics": 7,
    "excerpts": 1,
    "latest_topic_ms": 3600000,
    "topic_windows": 7,
    "topic_failed": 0,
    "topic_waiting": 1,
}


def detail(full: bool) -> dict:
    rows = []
    for i, (kind, title, done) in enumerate(
        [
            ("live_segment.asr", "转写", 120),
            ("live_segment.correct", "校对", 118),
            ("transcript.reading_layout", "分句分段", 19),
            ("live.topics", "时间轴", 7),
        ]
    ):
        row = {
            "kind": kind,
            "stage": title,
            "pending": int(i >= 2),
            "running": int(i == 1),
            "reconciling": int(i == 1),
            "failures": 0,
            "unrecovered_failures": 0,
            "retries": 0,
            "last_at": AT,
            "last_error": None,
            "last_task_id": key(10 + i),
            "state": ["SUCCESS", "RUNNING", "QUEUED", "QUEUED"][i],
            "issues": [],
        }
        if full:
            row["counts"] = {
                **COUNTS,
                "completed": done,
                "queued": int(i >= 2),
                "executions": done + int(i == 1) * 2,
            }
            if i == 1:
                row["issues"] = [
                    {
                        "task_id": key(99),
                        "state": "RECONCILING",
                        "reason": None,
                        "sequence": 119,
                        "start_ms": 4760000,
                        "end_ms": 4780000,
                        "scope": "分片 #119 · 01:19:20–01:19:40",
                        "verified_start": True,
                    }
                ]
        rows.append(row)
    return {
        "id": key(1),
        "content_id": key(2),
        "creator_id": CREATOR,
        "creator_name": "海风",
        "platform": "bilibili",
        "platform_state": "LIVE",
        "session_state": "ACTIVE",
        "recording_state": "RECORDING",
        "ai_state": "RUNNING",
        "started_at": AT,
        "ended_at": None,
        "recorded_ms": 4800000,
        "lag_ms": None,
        "detected_at": AT,
        "revision": 1,
        "stage_health": rows,
        "processing": RESULT if full else None,
    }


def verify(browser: Browser, width: int, height: int, dark: bool = False) -> None:
    page = browser.new_page(
        viewport={"width": width, "height": height},
        has_touch=width <= 390,
        service_workers="block",
        color_scheme="dark" if dark else "light",
        reduced_motion="reduce",
    )
    page.set_default_timeout(4000)
    errors = []
    requests = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def serve(route: Route) -> None:
        url = urlsplit(route.request.url)
        if url.hostname != "live-policy.invalid":
            route.abort()
        elif url.path.startswith("/api/v1/"):
            path = url.path.removeprefix("/api/v1")
            if route.request.method != "GET":
                errors.append(path)
                route.abort()
                return
            if path == LIVE:
                full = parse_qs(url.query).get("include_processing") == ["true"]
                requests.append(full)
                value = detail(full)
            elif path.endswith(("/stream", "/live-summary", "/timeline")):
                route.fulfill(status=204)
                return
            else:
                value = {
                    "/session": FIXTURES["sessionFixture"],
                    "/fake/credentials": FIXTURES["credentialPageFixture"],
                    "/auth-sessions/verification": None,
                    "/external-services": FIXTURES["externalServicesFixture"],
                    "/external-services/deepseek-credential": FIXTURES[
                        "deepSeekCredentialFixture"
                    ],
                    "/external-services/financial-credentials": FIXTURES[
                        "financialCredentialsFixture"
                    ],
                    "/health": FIXTURES["healthFixture"],
                    "/snapshot": FIXTURES["snapshotFixture"],
                    LIVE + "/playback": {"session_id": key(1), "items": []},
                }.get(path, {"items": [], "next_cursor": None})
            route.fulfill(content_type="application/json", body=json.dumps(value))
        elif url.path.startswith("/assets/"):
            route.fulfill(path=BUNDLE / url.path[1:])
        else:
            route.fulfill(path=BUNDLE / "index.html")

    page.route("**/*", serve)
    page.goto(ORIGIN + "/live/" + key(1))
    trigger = page.get_by_role("button", name="AI 处理进度", exact=True)
    expect(trigger).to_be_visible()
    assert requests and not any(requests)
    trigger.click()
    dialog = page.get_by_role("dialog", name="AI 处理进度")
    expect(dialog.get_by_text("校对有 1 项待对账", exact=False)).to_be_visible()
    assert requests[-1]
    expect(dialog.get_by_role("listitem")).to_have_count(5)
    expect(dialog).to_contain_text("落后 40 秒")
    expect(dialog).to_contain_text("该处录像不可用")

    def fit():
        assert dialog.evaluate("""d=> [d,...d.querySelectorAll('[data-dialog-section],li,li button,dl')].every(
          el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1)""")

    fit()
    layout = dialog.locator('button[data-id="transcript.reading_layout"]')
    layout.focus()
    page.keyboard.press("Enter")
    expect(layout).to_have_attribute("aria-expanded", "true")
    expect(dialog.get_by_text("句子断点")).to_be_visible()
    fit()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    trigger.click()
    expect(dialog).to_be_visible()
    expect(layout).to_have_attribute("aria-expanded", "false")
    link = dialog.locator('a[data-id="heldlive_segment.correct"]')
    expect(link).to_have_attribute(
        "href",
        "/tasks?live_session_id=" + key(1) + "&kind=live_segment.correct&metric=held",
    )
    link.click()
    page.wait_for_url("**/tasks?**")
    page.go_back()
    expect(dialog).to_be_visible()
    expect(link).to_be_focused()
    assert not errors, errors
    page.close()
    print(
        width,
        height,
        "深色" if dark else "浅色",
        "按需读取、任务、缺口、键盘、返回与布局通过",
    )


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as playwright:
        chrome = playwright.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for w, h in [(1440, 900), (768, 1024), (390, 844), (320, 640)]:
                verify(chrome, w, h)
            verify(chrome, 1190, 860, True)
        finally:
            chrome.close()
