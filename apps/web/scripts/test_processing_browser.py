"""ADR-320 只读进度弹窗。Chrome 只能读取本机构建与下列合成响应。"""

import json
from urllib.parse import parse_qs, urlsplit

from browser_preflight import require_local_browser
from playwright.sync_api import Browser, Route, expect, sync_playwright
from test_live_ai_browser import BUNDLE, CREATOR, FIXTURES, ORIGIN, key, line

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
    task_path = "/tasks/" + key(99)
    task = {
        **FIXTURES["taskFixture"],
        "id": key(99),
        "content_id": key(2),
        "kind": "live_segment.correct",
        "state": "RECONCILING",
        "attempt_no": 2,
        "updated_at": AT,
        "context": {
            "live_session_id": key(1),
            "content_title": "盘后复盘",
            "sequence": 119,
            "playback_start_ms": 4760000,
            "bills": [
                {
                    "currency": "CNY",
                    "amount": None,
                    "estimated": False,
                    "pending": False,
                    "unknown": True,
                }
            ],
        },
    }
    reservation = key(501)
    bill = {
        "provider": "deepseek",
        "model_id": "fixture-model",
        "state": "unknown",
        "currency": "CNY",
        "audio_seconds": None,
        "created_at": AT,
    }
    call = {
        **bill,
        "id": reservation,
        "run_id": key(502),
        "attempt_no": 2,
        "service": "llm",
        "model_version": None,
        "tool": None,
        "amount": None,
        "estimated": False,
        "input_tokens": 0,
        "output_tokens": 0,
        "pages": None,
    }
    usage = {
        **bill,
        "reservation_id": reservation,
        "task_id": task["id"],
        "task_kind": task["kind"],
        "content_title": task["context"]["content_title"],
        "creator_name": "海风",
        "estimated_amount": "0.01",
        "actual_amount": None,
        "tokens": 0,
    }
    errors = []
    requests = []
    held: list[Route] = []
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
                if full and requests.count(True) == 1:
                    held.append(route)
                    return
                value = detail(full)
            elif path == "/tasks":
                params = parse_qs(url.query)
                assert params["live_session_id"] == [key(1)]
                assert params["kind"] == ["live_segment.correct"]
                assert params["q"] == ["本场对账"]
                value = {
                    "items": [task],
                    "total_count": 1,
                    "next_cursor": None,
                    "summary": {
                        "active": 0,
                        "waiting": 0,
                        "attention": 1,
                        "partial": 0,
                        "completed_today": 0,
                    },
                }
            elif path == task_path + "/trace":
                # 同模型、同时间、相同短编号，必须用完整预留编号定位到第二次尝试。
                calls = []
                if parse_qs(url.query)["section"] == ["calls"]:
                    calls = [
                        {**call, "attempt_no": 1, "id": key(503), "run_id": key(504)},
                        call,
                    ]
                value = {"items": calls, "total_count": len(calls), "next_cursor": None}
            elif path == "/external-services/usage":
                assert parse_qs(url.query)["q"] in ([reservation], [task["id"]])
                value = {"items": [usage], "total_count": 1, "next_cursor": None}
            elif path == task_path:
                value = task
            elif path.endswith("/transcript"):
                value = {
                    "items": [
                        {**line(i), "start_ms": i * 40000, "end_ms": i * 40000 + 20000}
                        for i in range(95, 120)
                    ],
                    "next_cursor": None,
                }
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
    trigger.evaluate("""el => el.addEventListener('click', () => {
      const start = performance.now();
      const sample = () => {
        const preview = document.querySelector('[aria-label="上次同步的处理进度"]');
        if (preview?.getBoundingClientRect().height && preview.querySelector('li')) {
          window.previewMs = performance.now() - start;
        } else if (performance.now() - start < 4000) requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
    }, {once: true})""")
    with page.expect_request("**/live-sessions/*?include_processing=true"):
        trigger.click()
    dialog = page.get_by_role("dialog", name="AI 处理进度")
    preview = dialog.get_by_label("上次同步的处理进度")
    expect(preview.get_by_role("listitem")).to_have_count(4)
    expect(preview).to_contain_text("待对账")
    expect(preview.get_by_role("link")).to_have_count(0)
    assert preview.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.wait_for_function("() => window.previewMs !== undefined")
    print(width, "点击至已有进度首帧 ms", page.evaluate("window.previewMs"))
    assert len(held) == 1
    held.pop().fulfill(json=detail(True))
    expect(preview).to_have_count(0)
    expect(dialog.get_by_text("校对有 1 项待对账", exact=False)).to_be_visible()
    assert requests[-1]
    expect(dialog.get_by_role("listitem")).to_have_count(5)
    expect(dialog).to_contain_text("落后 40 秒")
    expect(dialog).to_contain_text("该处录像不可用")

    def fit():
        assert dialog.evaluate("""d=> [d,...d.querySelectorAll('[data-dialog-section],li,li button,dl')].every(
          el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1)""")

    fit()
    history = dialog.get_by_role("button", name="历史记录")
    expect(history).to_contain_text("累计执行")
    history.press("Enter")
    expect(history).to_have_text("历史记录")
    details = dialog.get_by_role("region", name="本场执行历史")
    expect(details).to_be_in_viewport(ratio=0.99)
    expect(details.get_by_text("追加重试 0 次")).to_be_visible()
    expect(details.get_by_role("link", name="累计执行")).to_have_attribute(
        "href", "/tasks?live_session_id=" + key(1) + "&metric=executions"
    )
    fit()
    history.press("Space")
    expect(details).to_be_hidden()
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
    expect(page.get_by_test_id("tasks-page")).to_be_visible()
    expect(page.locator(".fi-dialog-overlay")).to_have_count(0)
    page.go_back()
    expect(dialog).to_be_visible()
    expect(link).to_be_focused()
    # 进入校对任务详情后，「返回直播」应找回展开项、原入口和逐字稿阅读位置。
    page.keyboard.press("Escape")
    tabs = page.get_by_role("group", name="切换工作区")
    transcript = tabs.get_by_role("button", name="逐字稿", exact=True)
    transcript.click()
    pane = page.get_by_label("逐字稿分片", exact=True)
    passage = pane.locator(f'article[data-source-segment-ids~="{key(209)}"]').first
    expect(passage).to_be_attached()
    offset = passage.evaluate("""el => {
        const pane = el.closest('[aria-label="逐字稿分片"]');
        pane.scrollTop += el.getBoundingClientRect().top - pane.getBoundingClientRect().top + 8;
        return pane.scrollTop;
    }""")
    assert offset > 100
    trigger.click()
    layout.click()
    expect(layout).to_have_attribute("aria-expanded", "true")
    link.evaluate("el => el.scrollIntoView({block:'center'})")
    link.click()
    row = page.get_by_test_id("tasks-page").locator(f'a[href^="{task_path}?"]')
    expect(row).to_have_attribute(
        "href", task_path + "?from=live&live_session_id=" + key(1)
    )
    row.click()
    task_page = page.get_by_test_id("task-detail-page")
    # 任务范围只显示明细，点击标题回到正文。
    task_page.get_by_role("link", name="前往处理 · 用量与费用").click()
    expect(page).to_have_url(ORIGIN + "/settings/billing?task=" + task["id"])
    records = page.get_by_role("table", name="调用记录")
    title = records.get_by_role("link", name="盘后复盘")
    expect(title).to_be_in_viewport()
    expect(records.get_by_role("link", name="定位调用")).not_to_be_focused()
    title.click()
    expect(task_page).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    # 按单笔预留进入费用页，再定位本次尝试，关闭抽屉返回原场。
    fee = task_page.get_by_role("button", name="查看调用信息，费用 待对账")
    fee.click()
    drawer = page.get_by_role("dialog", name="更多详情")
    target_bill = drawer.locator(
        f'a[href="/settings/billing?reservation={reservation}"]'
    )
    expect(target_bill).to_have_text("查看该笔预留")
    target_bill.click()
    expect(page).to_have_url(ORIGIN + "/settings/billing?reservation=" + reservation)
    locate = records.get_by_role("link", name="定位调用")
    expect(locate).to_have_attribute(
        "href", task_path + "?from=live&live_session_id=" + key(1)
    )
    expect(locate).to_be_focused()
    expect(locate).to_be_in_viewport()
    assert locate.evaluate("""el => {
        const r = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2))
    }""")
    page.keyboard.press("Enter")
    hit = drawer.get_by_text("账单对应调用 · 第 2 次尝试", exact=False)
    expect(hit).to_be_focused()
    expect(hit).to_be_in_viewport()
    expect(
        hit.locator("..").get_by_role("link", name="查看该笔预留")
    ).to_have_attribute("href", "/settings/billing?reservation=" + reservation)
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    expect(task_page.get_by_role("button", name="更多详情")).to_be_focused()
    task_page.get_by_role("link", name="返回直播", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/live/" + key(1))
    expect(link).to_be_focused()
    expect(link).to_be_in_viewport()
    expect(layout).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()
    expect(passage).to_be_attached()
    expect(pane).to_have_js_property("scrollTop", offset)
    # 主动定位本次任务产出时，应能直接阅读，不被之前的弹窗遮挡。
    trigger.click()
    link.click()
    row.click()
    task_page.get_by_role("link", name="定位分片").click()
    expect(page).to_have_url(ORIGIN + "/live/" + key(1))
    expect(page.get_by_role("link", name="返回任务详情")).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(
        pane.locator(f'article[data-source-segment-ids~="{key(219)}"]').first
    ).to_be_in_viewport()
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
