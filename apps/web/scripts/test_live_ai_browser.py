"""使用本地构建和合成响应检查直播自动处理入口、排版来源、重新处理预览和窄屏布局。"""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright
from test_live_lookup import key, line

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


def verify_reading(page: Page, routes: dict[str, object]) -> None:
    texts = ["跨片", "合句。", "临时正文。", "旧版正文。", "离线正文。", "恢复正文。"]
    segments = [line(index) for index in range(len(texts))]
    sources = (
        "deterministic",
        "model",
        None,
        "unknown",
        "simulated",
        "settled_fallback",
    )
    for index, (segment, source) in enumerate(zip(segments, sources, strict=True)):
        segment["text"] = texts[index]
        if index < 5:
            segment["corrected_version_id"] = key(400 + index)
        if source is not None:
            ends = [len(texts[index])] if index else []
            segment["reading_breaks"] = {
                "layout_version_id": key(500 + index),
                "sentence_ends": ends,
                "paragraph_ends": ends,
                "simulated": source == "simulated",
                # 老响应不带来源，不能视为模型分段。
                **({"source": source} if source != "unknown" else {}),
            }
    path = "/live-sessions/" + key(1)
    routes[path] = {
        "id": key(1),
        "content_id": key(2),
        "creator_id": CREATOR,
        "platform": "bilibili",
        "platform_state": "OFFLINE",
        "session_state": "CLOSED",
        "recording_state": "STOPPED",
        "recording_stop_reason": "STREAM_ENDED",
        "ai_state": "SUCCESS",
        "started_at": "2026-12-17T00:00:00Z",
        "ended_at": "2026-12-17T00:00:06Z",
        "recorded_ms": 6000,
        "lag_ms": None,
        "revision": 1,
        "detected_at": "2026-12-17T00:00:00Z",
        "analysis_progress": {
            "audio_bps": 10000,
            "transcript_bps": 10000,
            "correction_bps": 8333,
            "correction_model_bps": 6667,
            "reading_bps": 5000,
            "reading_model_bps": 1667,
            "reading_deterministic_bps": 1667,
            "reading_fallback_bps": 1667,
            "timeline_bps": 0,
            "summary_state": "NONE",
            "summary_message": "",
            "task_id": None,
        },
    }
    routes[path + "/playback"] = {"session_id": key(1), "items": []}
    routes[f"/contents/{key(2)}/transcript"] = {"items": segments, "next_cursor": None}
    # 复制写入临时页面，绝不接触系统剪贴板。
    page.add_init_script("""Object.defineProperty(navigator, "clipboard", {
      value: {writeText: async text => { window.copiedText = text; }}
    })""")
    page.goto(ORIGIN + "/live/" + key(1))
    page.get_by_role("button", name="AI 处理进度", exact=True).click()
    dialog = page.get_by_role("dialog", name="AI 处理进度")
    coverage = dialog.get_by_role("region", name="已登记媒体覆盖率")
    expected = {
        "音频覆盖": "100.00%",
        "直播转写覆盖": "100.00%",
        "逐字稿校对覆盖": "83.33%",
        "分段覆盖": "50.00%",
        "主题时间轴引用覆盖": "0.00%",
        "模型校对覆盖": "66.67%",
        "模型分段覆盖": "16.67%",
        "原文边界覆盖": "16.67%",
        "系统补偿覆盖": "16.67%",
    }
    expect(coverage.locator("dt")).to_have_count(len(expected))
    for label, value in expected.items():
        expect(
            coverage.get_by_text(label, exact=True).locator("..").locator("dd")
        ).to_have_text(value)
    expect(coverage).to_contain_text("覆盖率不代表质量")
    assert coverage.evaluate("""node => [node, ...node.querySelectorAll('dl, dl div')]
        .every(el => el.scrollWidth <= el.clientWidth + 1)""")
    assert dialog.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    tabs = page.get_by_role("group", name="切换工作区")
    tabs.get_by_role("button", name="逐字稿", exact=True).click()
    pane = page.get_by_label("逐字稿分片", exact=True)
    sentence = pane.get_by_role("button", name="跨片合句。", exact=True)
    expect(sentence).to_have_attribute("aria-description", "原文边界 · 模型分段")
    for text, label in (
        ("临时正文。", "临时排版"),
        ("旧版正文。", "来源未知"),
        ("离线正文。", "模拟排版"),
        ("恢复正文。", "系统补偿"),
    ):
        expect(pane.get_by_role("button", name=text, exact=True)).to_have_attribute(
            "aria-description", label
        )
    for label in (
        "原文边界",
        "模型分段",
        "临时排版",
        "来源未知",
        "模拟排版",
        "系统补偿",
    ):
        expect(pane).not_to_contain_text(label)
    assert pane.evaluate("""node => [node, ...node.querySelectorAll('[data-transcript-paragraph]')]
        .every(el => el.scrollWidth <= el.clientWidth + 1)""")
    search = page.get_by_role("searchbox", name="搜索整场逐字稿")
    search.fill("模型分段")
    expect(page.get_by_text("没有找到匹配的内容", exact=True)).to_be_visible()
    expect(pane.locator("mark")).to_have_count(0)
    search.fill("片合")
    expect(pane.locator("mark[data-active-search-hit]")).to_have_text("片合")
    search.press("Escape")
    expect(search).to_have_value("")
    copy = page.get_by_role("button", name="复制整场逐字稿")
    expect(copy).to_have_text("")
    expect(copy).to_have_attribute("title", "复制整场逐字稿")
    copy.click()
    assert page.evaluate("window.copiedText") == "\n\n".join(texts)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def verify_reprocess(page: Page, routes: dict[str, object]) -> None:
    # 第二部分有同号分片，向导只能选择第一部分。重载以隔离上一项的逐字稿缓存。
    routes[f"/contents/{key(2)}/transcript"] = {
        "items": [
            *[line(i) for i in range(20)],
            {**line(1), "part_no": 2, "sequence_no": 0, "text": "第二部分同号分片。"},
        ],
        "next_cursor": None,
    }
    receipt = {
        "digest": "a" * 64,
        "scope": "分片 #0",
        "impact": "保留当前稿，生成候选版本。",
        "cost": "按实际使用量结算。",
        "task_id": None,
    }
    previews: list[object] = []
    blocked: list[str] = []

    def preview_only(route: Route) -> None:
        request = route.request
        if not request.url.startswith(ORIGIN + "/"):
            blocked.append("外部请求")
            route.abort()
        elif request.method == "GET":
            route.fallback()  # 仍由本地构建及合成响应处理。
        elif (
            request.method == "POST"
            and request.url == f"{ORIGIN}/api/v1/live-sessions/{key(1)}/reprocess"
            and request.post_data_json
            in ({"stage": "asr", "sequence": 0}, {"stage": "summary"})
            and request.headers.get("x-csrf-token")
            == FIXTURES["sessionFixture"]["csrf_token"]
            and request.headers.get("idempotency-key")
            not in (None, "", receipt["digest"])
        ):
            previews.append(request.post_data_json)
            if request.post_data_json["stage"] == "summary":
                route.fulfill(
                    json={
                        **receipt,
                        "scope": "整场",
                        "impact": "保留已有总结和时间轴。",
                    }
                )
            else:
                route.fulfill(json=receipt)
        else:
            blocked.append(request.method + " " + urlsplit(request.url).path)
            route.abort()

    page.route("**/*", preview_only)
    page.reload()
    progress = page.get_by_role("button", name="AI 处理进度", exact=True)
    expect(progress).to_be_visible()
    expect(page.get_by_role("button", name="重新处理", exact=True)).to_have_count(0)
    header = page.locator("header.detail-header")
    for name in ("录制诊断", "AI 处理进度", "更多操作"):
        expect(header.get_by_role("button", name=name, exact=True)).to_be_visible()
    more = header.get_by_role("button", name="更多操作")
    more.click()
    expect(page.get_by_role("button", name="删除直播记录")).to_be_visible()
    page.keyboard.press("Escape")
    expect(more).to_be_focused()
    # 页面恢复滚动位置时，分次读取可能跨帧。一次测量同一行的所有操作。
    metrics = progress.evaluate("""trigger => Array.from(
        trigger.parentElement.querySelectorAll("button"), el => {
            const rect = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            const icon = el.querySelector("svg").getBoundingClientRect();
            const label = el.querySelector("span").getBoundingClientRect();
            return [rect.top, rect.height, style.fontSize, style.paddingLeft,
                    style.columnGap, icon.width, icon.height, label.width > 1];
        })""")
    assert len(metrics) == 3, metrics
    assert all(item == metrics[0] for item in metrics), metrics
    assert metrics[0][-1] == (header.evaluate("el => el.clientWidth") >= 576), metrics
    if page.evaluate("matchMedia('(pointer: coarse)').matches"):
        assert metrics[0][1] >= 44, metrics
    assert header.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    progress.click()
    parent = page.get_by_role("dialog", name="AI 处理进度")
    trigger = parent.get_by_role("button", name="重新处理", exact=True)
    original = parent.element_handle()
    progress_body = parent.locator('[data-dialog-section="body"]')
    saved = progress_body.evaluate("el => { el.scrollTop = 96; return el.scrollTop }")
    trigger.click()
    dialog = page.get_by_role("dialog")

    def check_layout() -> None:
        # get_by_role 会排除被 aria-hidden 遮住的父弹窗，另查实际节点和遮罩。
        expect(page.locator('[role="dialog"]')).to_have_count(1)
        expect(page.locator(".fi-dialog-overlay")).to_have_count(1)
        if dialog.get_by_role("heading", name="重新生成总结").count() == 0:
            assert dialog.evaluate("(node, previous) => node === previous", original)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert dialog.evaluate("""root => [root, ...root.querySelectorAll(
            '[data-dialog-section], dl, dd, select, button'
        )].every(el => {
            const rect = el.getBoundingClientRect();
            return rect.left >= -1 && rect.right <= innerWidth + 1
                && el.scrollWidth <= el.clientWidth + 1;
        })""")

    stage = dialog.get_by_role("radiogroup", name="处理阶段")
    expect(stage.get_by_role("radio")).to_have_count(4)
    expect(stage.get_by_role("radio", name="整场总结")).to_have_count(0)
    expect(stage.get_by_role("radio", name="音频转写")).to_be_checked()
    options = dialog.get_by_role("radiogroup", name="选择分片")
    expect(options.get_by_role("radio")).to_have_count(20)
    expect(options).not_to_contain_text("第二部分同号分片")
    search = dialog.get_by_role("searchbox", name="搜索分片")
    preview = dialog.get_by_role("button", name="预览影响和费用")
    expect(preview).to_be_disabled()
    check_layout()
    search.fill("离线分片 17")
    expect(options.get_by_role("radio")).to_have_count(1)
    expect(options.locator("mark")).to_have_text("离线分片 17")
    search.press("Escape")
    expect(search).to_have_value("")
    search.fill("00:19")
    expect(options.get_by_role("radio")).to_have_count(1)
    expect(options).to_contain_text("#19")
    search.press("Escape")
    expect(options.get_by_role("radio")).to_have_count(20)
    options.get_by_text("#0", exact=True).click()
    segment = options.get_by_role("radio", name="#0", exact=False)
    expect(segment).to_be_checked()
    for label in ("校对", "分段", "转写"):
        stage.get_by_text(label, exact=True).click()
        expect(segment).to_be_checked()
    check_layout()
    expect(preview).to_be_enabled()
    check_layout()
    assert not previews
    preview.click()
    expect(dialog.get_by_role("heading", name="确认处理范围")).to_be_visible()
    for field in ("scope", "impact", "cost"):
        expect(dialog.get_by_text(str(receipt[field]), exact=True)).to_be_visible()
    # 只做可点击性检查，不触发确认。
    dialog.get_by_role("button", name="确认并提交").click(trial=True)
    check_layout()
    dialog.get_by_role("button", name="修改范围").click()
    expect(segment).to_be_checked()
    expect(segment).to_be_focused()
    dialog.get_by_role("button", name="返回进度").click()
    expect(parent).to_be_visible()
    expect(trigger).to_be_focused()
    assert progress_body.evaluate("el => el.scrollTop") == saved
    check_layout()
    trigger.click()
    expect(segment).to_be_checked()
    expect(segment).to_be_focused()
    check_layout()
    dialog.get_by_role("button", name="关闭", exact=True).click()
    expect(page.locator('[role="dialog"]')).to_have_count(0)
    expect(page.locator(".fi-dialog-overlay")).to_have_count(0)
    expect(progress).to_be_focused()
    progress.click()
    trigger.click()
    expect(segment).not_to_be_checked()
    page.keyboard.press("Escape")
    expect(page.locator('[role="dialog"]')).to_have_count(0)
    expect(progress).to_be_focused()
    routes[f"/contents/{key(2)}/live-summary"] = {
        "session_id": key(1),
        "content_id": key(2),
        "task_id": key(3),
        "version": "c" * 64,
        "title": "整场复盘与下一阶段的关键问题",
        "brief": {
            "heading": "开场",
            "text": "复盘本周讨论的关键问题。",
            "anchor_ids": [],
        },
        "sections": [],
        "citations": [],
        "partial": False,
        "simulated": False,
        "gaps": [],
        "limitations": [],
        "transcribed_bps": 10000,
    }
    page.reload()
    page.get_by_role("button", name="总结", exact=True).click()
    copy = page.get_by_role("button", name="复制整场总结")
    expect(copy).to_have_text("")
    expect(copy).to_have_attribute("title", "复制整场总结 · 当前稿 · " + "c" * 64)
    expect(page.get_by_text("当前稿 · cccccccc")).to_have_count(0)
    regenerate = page.get_by_role("button", name="重新生成总结", exact=True)
    expect(regenerate).to_be_visible()
    assert regenerate.evaluate(
        "el => el.parentElement.scrollWidth <= el.parentElement.clientWidth + 1"
    )
    assert previews == [{"stage": "asr", "sequence": 0}]
    regenerate.click()
    expect(dialog.get_by_label("处理阶段")).to_have_count(0)
    expect(dialog.get_by_text(str(receipt["cost"]), exact=True)).to_be_visible()
    dialog.get_by_role("button", name="确认重新生成").click(trial=True)
    check_layout()
    dialog.get_by_role("button", name="取消").click()
    expect(dialog).to_be_hidden()
    expect(regenerate).to_be_focused()
    assert previews == [{"stage": "asr", "sequence": 0}, {"stage": "summary"}]
    assert not blocked, blocked


def verify_overview(page: Page, routes: dict[str, object]) -> None:
    account = {
        "id": key(7),
        "creator_id": CREATOR,
        "platform": "bilibili",
        "external_id": "1234567890",
        "room_id": "654321",
        "live_enabled": True,
        "room_binding_state": "VERIFIED",
        "publication_enabled": True,
        "live_status": "OFFLINE",
        "revision": 1,
    }
    monitor = {
        "account_id": key(7),
        "creator_id": CREATOR,
        "platform": "bilibili",
        "platform_nickname": "午后观察",
        "state": "LIVE",
        "reason": None,
    }
    live = {
        "id": key(1),
        "creator_id": CREATOR,
        "content_id": key(2),
        "avatar_account_id": key(7),
        "platform_nickname": "午后观察",
        "platform": "bilibili",
        "platform_state": "LIVE",
        "session_state": "ACTIVE",
        "recording_state": "RECORDING",
        "ai_state": "RUNNING",
        "recorded_ms": 6000,
        "detected_at": "2026-12-17T00:00:00Z",
        "ended_at": None,
        "reading_stages": [{"kind": "live_segment.correct", "state": "RUNNING"}],
        "title": "午后复盘",
        "revision": 1,
    }
    routes["/live-monitors"] = {"items": [monitor]}
    routes["/live-sessions"] = {"items": [live], "total_count": 1, "next_cursor": None}
    routes["/creators"] = {
        "items": [routes[PROFILE]],
        "accounts": [account],
        "next_cursor": None,
    }
    routes[PROFILE + "/accounts"] = {"items": [account], "next_cursor": None}
    page.goto(ORIGIN + "/")
    header = page.locator(".page-header")
    expect(header.locator("p")).to_have_text("查看在播场次、近期记录、任务和费用")
    expect(page.get_by_role("link", name="午后复盘")).to_have_attribute(
        "href", "/live/" + key(1)
    )
    expect(header.get_by_role("link", name="进入直播")).to_have_count(0)
    expect(header).not_to_contain_text("午后观察")
    assert header.evaluate("""h => {
      const title = h.querySelector('h1').getBoundingClientRect();
      const subtitle = h.querySelector('p').getBoundingClientRect();
      return h.scrollWidth <= h.clientWidth + 1 && subtitle.top >= title.bottom &&
        Math.abs(subtitle.left - title.left) < 2;
    }""")
    for path in ("/", "/live"):
        if path != "/":
            page.goto(ORIGIN + path)
        row = page.get_by_role("link", name="午后复盘")
        expect(row).to_be_visible()
        expect(row).to_contain_text("直播中")
        expect(row).not_to_contain_text("逐字稿")
    panel = page.get_by_role("region", name="直播监控")
    expect(panel.get_by_role("link", name="进入直播")).to_have_count(0)
    expect(panel.get_by_role("button", name="查看直播记录")).to_be_visible()
    page.goto(ORIGIN + "/creators")
    row = page.get_by_role("group", name="B站账号")
    expect(row.get_by_text("直播中", exact=True)).to_be_visible()
    row.get_by_role("link").click()
    card = page.locator("#account-" + key(7))
    expect(card.get_by_text("直播中", exact=True)).to_be_visible()
    assert card.evaluate("c => c.scrollWidth <= c.clientWidth + 1")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def verify(browser: Browser, width: int, height: int, *, dark: bool = False) -> None:
    page = browser.new_page(
        viewport={"width": width, "height": height},
        has_touch=width <= 390,
        service_workers="block",
        color_scheme="dark" if dark else "light",
    )
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    routes: dict[str, object] = {
        "/session": FIXTURES["sessionFixture"],
        "/health": FIXTURES["healthFixture"],
        "/snapshot": FIXTURES["snapshotFixture"],
        "/fake/credentials": FIXTURES["credentialPageFixture"],
        "/auth-sessions/verification": None,
        "/external-services": FIXTURES["externalServicesFixture"],
        "/external-services/deepseek-credential": FIXTURES["deepSeekCredentialFixture"],
        "/external-services/financial-credentials": FIXTURES[
            "financialCredentialsFixture"
        ],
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
            if path not in routes and path in (
                "/stream",
                f"/contents/{key(2)}/timeline",
                f"/contents/{key(2)}/live-summary",
            ):
                route.fulfill(status=204)
                return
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
    verify_reading(page, routes)
    verify_reprocess(page, routes)
    verify_overview(page, routes)
    assert not errors, errors
    page.close()
    print(
        f"{width}×{height} 博主详情、旧入口、分段来源、覆盖率、搜索复制、两处预览、取消与布局通过"
    )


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
