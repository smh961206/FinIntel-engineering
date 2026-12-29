"""Web 体验优化的离线浏览器验收：状态恢复、分栏、搜索、外观与性能样本。"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import (
    Browser,
    Page,
    Route,
    expect,
    sync_playwright,
)

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://optimizations.invalid"


def uuidish(prefix: str, index: int) -> str:
    return f"{prefix}{index:04d}-0000-4000-8000-{index:012d}"


def fixture_state() -> dict[str, object]:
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
    detail_id = uuidish("d", 1)
    content_id = uuidish("c", 1)
    creator_id = uuidish("a", 1)
    closed = {
        "id": detail_id,
        "creator_id": creator_id,
        "creator_name": "普通博主",
        "platform_nickname": "海风直播号",
        "title": "年度策略复盘",
        "avatar_account_id": None,
        "content_id": content_id,
        "platform": "bilibili",
        "platform_state": "OFFLINE",
        "session_state": "CLOSED",
        "recording_state": "STOPPED",
        "recording_stop_reason": "STREAM_ENDED",
        "ai_state": "SUCCESS",
        "started_at": "2026-12-17T00:00:00Z",
        "ended_at": "2026-12-17T01:00:00Z",
        "recorded_ms": 3_600_000,
        "lag_ms": None,
        "revision": 1,
        "detected_at": "2026-12-17T00:00:00Z",
    }
    base = [
        {
            **closed,
            "id": uuidish("e", 1),
            "title": "正在直播场次",
            "platform_nickname": "直播账号",
            "platform_state": "LIVE",
            "session_state": "ACTIVE",
            "recording_state": "RECORDING",
            "recorded_ms": 1200,
            "ended_at": None,
        },
        {
            **closed,
            "id": uuidish("e", 2),
            "title": "等待下播场次",
            "platform_nickname": "待确认账号",
            "session_state": "SUSPECT_END",
            "recording_state": "FAILED",
            "ended_at": None,
        },
        {
            **closed,
            "id": uuidish("e", 3),
            "title": "正在收尾场次",
            "platform_nickname": "收尾账号",
            "session_state": "FINALIZING",
            "recording_state": "PERMISSION_REVIEW",
            "ended_at": None,
        },
        closed,
        {
            **closed,
            "id": uuidish("e", 4),
            "title": "停止跟踪场次",
            "platform_nickname": "停止账号",
            "session_state": "INTERRUPTED",
            "recording_state": "INTERRUPTED",
            "recording_stop_reason": None,
        },
    ]
    for index in range(24):
        base.append(
            {
                **closed,
                "id": uuidish("f", index + 1),
                "content_id": uuidish("b", index + 1),
                "title": f"历史回放 {index + 1}",
                "platform_nickname": f"历史账号 {index + 1}",
                "detected_at": f"2026-12-{16 - (index % 7):02d}T{index % 24:02d}:00:00Z",
                "started_at": f"2026-12-{16 - (index % 7):02d}T{index % 24:02d}:00:00Z",
            }
        )
    remote = {
        **closed,
        "id": uuidish("9", 1),
        "content_id": uuidish("8", 1),
        "title": "远端年度复盘",
        "platform_nickname": "远端账号",
        "creator_name": "海风财经",
    }
    creator = {
        "id": creator_id,
        "name": "海风说财经",
        "active": True,
        "live_platform": "bilibili",
        "created_at": "2026-12-15T00:00:00Z",
        "revision": 1,
    }
    account = {
        "id": uuidish("7", 1),
        "creator_id": creator_id,
        "platform": "bilibili",
        "external_id": "UID-10001",
        "platform_nickname": "海风直播号",
        "live_enabled": True,
        "publication_enabled": True,
        "room_binding_state": "VERIFIED",
        "room_id": "10001",
        "revision": 1,
    }
    task = fixtures["taskFixture"]
    running = {
        **task,
        "id": uuidish("6", 1),
        "kind": "runtime.fake",
        "state": "RUNNING",
        "control": "paused",
        "progress": 0.42,
    }
    success = {
        **task,
        "id": uuidish("6", 2),
        "kind": "ai.fake",
        "state": "SUCCESS",
        "progress": 1,
    }
    corrected = {
        **task,
        "id": uuidish("6", 3),
        "kind": "live_segment.correct",
        "content_id": content_id,
        "state": "SUCCESS",
        "progress": 1,
        "result_version_ids": [uuidish("2", 5)],
        "context": {
            "content_title": "年度策略复盘",
            "creator_name": "海风财经",
            "platform": "bilibili",
            "live_session_id": detail_id,
            "scope": "第 1 段 · 分片 #12 · 00:24:00–00:24:30",
            "result_summary": "采纳 1 处校对修改",
            "result_preview": "今日关注上证指数。",
            "result_detail": {
                "version_id": uuidish("2", 5),
                "text": "今日关注上证指数。",
                "source_text": "今日关注上正指数。",
                "edits": [
                    {
                        "original": "上正指数",
                        "replacement": "上证指数",
                        "reason": "财经术语校对",
                    }
                ],
            },
            "simulated": False,
        },
    }
    unchanged = {
        **corrected,
        "id": uuidish("6", 4),
        "result_version_ids": [uuidish("2", 6)],
        "context": {
            **corrected["context"],
            "scope": "第 1 段 · 分片 #13 · 00:24:30–00:25:00",
            "result_summary": "采纳 0 处校对修改",
            "result_preview": "继续观察量能变化。",
            "result_detail": {
                "version_id": uuidish("2", 6),
                "text": "继续观察量能变化。",
                "source_text": "继续观察量能变化。",
                "edits": [],
            },
        },
    }
    monitors = [
        {
            "account_id": uuidish("5", 1),
            "creator_id": creator_id,
            "name": "海风财经",
            "platform_nickname": "海风直播号",
            "platform": "bilibili",
            "state": "UNKNOWN",
            "reason": "PAUSED",
            "checked_at": "2026-12-17T00:01:00Z",
            "last_success_at": "2026-12-17T00:00:00Z",
            "next_poll_at": None,
        }
    ]
    return {
        "fixtures": fixtures,
        "detail": closed,
        "sessions": base,
        "remote": remote,
        "creator": creator,
        "account": account,
        "tasks": [running, success, corrected, unchanged],
        "monitors": monitors,
        "large_history": False,
        "performance": False,
        "live_queries": [],
        "task_queries": [],
    }


def segments(count: int, prefix: str = "普通") -> list[dict[str, object]]:
    result = []
    for index in range(count):
        start = index * 1500
        result.append(
            {
                "id": uuidish("3", index + 1),
                "part_no": 1,
                "sequence_no": index,
                "start_ms": start,
                "end_ms": start + 1500,
                "precision": "SEGMENT",
                "raw_version_id": uuidish("2", index + 1),
                "corrected_version_id": uuidish("5", index + 1),
                "anchor_id": uuidish("4", index + 1),
                "text": "性能尾段"
                if index == count - 1
                else f"{prefix}分片 {index + 1}：市场策略与行业观察。",
            }
        )
    return result


def contains_query(item: dict[str, object], query: str) -> bool:
    haystack = json.dumps(item, ensure_ascii=False).lower()
    return all(term.lower() in haystack for term in query.split())


def check_calendar(page: Page, bundle: Path) -> None:
    trigger = page.get_by_role("button", name="日期范围筛选")
    popup = page.get_by_role("dialog", name="日期范围筛选")
    trigger.click()
    popup.get_by_role("button", name="今天", exact=True).click()
    expect(popup.get_by_label("开始日期")).to_have_value("2026-12-21")
    page.get_by_role("heading", name="总览", exact=True).click()
    expect(trigger).to_contain_text("开始日期")
    for width, height in [(1440, 900), (768, 900), (390, 844), (320, 640)]:
        page.set_viewport_size({"width": width, "height": height})
        page.emulate_media(color_scheme="dark" if width == 768 else "light")
        trigger.click()
        expect(popup.get_by_role("grid")).to_be_visible()
        expect(popup.locator("input[type=date]")).to_have_count(0)
        popup.get_by_label("开始日期").fill("2026-12-17")
        popup.get_by_label("结束日期").click()
        popup.get_by_role("button", name="2026年12月21日").click()
        expect(popup.get_by_label("结束日期")).to_have_value("2026-12-21")
        expect(popup.locator('[role="gridcell"][aria-selected=true]')).to_have_count(5)
        expect(popup).to_be_in_viewport(ratio=1)
        assert popup.evaluate("el => el.scrollWidth <= el.clientWidth")
        page.screenshot(path=bundle.parent / f"date-range-{width}.png")
        popup.get_by_label("结束日期").click()
        popup.get_by_role("button", name="2026年12月31日").click()
        expect(popup.get_by_label("结束日期")).to_have_value("2026-12-31")
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        expect(trigger).to_contain_text("开始日期")
        trigger.click()
        popup.get_by_label("开始日期").fill("2026-12-17")
        popup.get_by_label("结束日期").fill("2026-12-21")
        popup.get_by_role("button", name="应用").click()
        if width == 1440:
            page.reload()
        expect(trigger).to_contain_text("2026-12-21")
        assert trigger.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.get_by_role("button", name="清空日期范围").click()
        expect(trigger).to_contain_text("开始日期")


def run_checks(
    browser: Browser, bundle: Path, dates_only: bool = False
) -> dict[str, object]:
    state = fixture_state()
    fixtures = state["fixtures"]
    assert isinstance(fixtures, dict)
    context = browser.new_context(
        viewport={"width": 1440, "height": 700},
        service_workers="block",
        timezone_id="America/Los_Angeles" if dates_only else None,
    )
    errors: list[str] = []
    page = context.new_page()
    page.set_default_timeout(12_000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        query = parse_qs(parsed.query)
        q = query.get("q", [""])[0]
        if parsed.netloc != "optimizations.invalid" or route.request.method != "GET":
            errors.append(
                "非预期请求 " + route.request.method + " " + parsed.netloc + path
            )
            route.abort()
            return
        if (
            path
            in {
                "/",
                "/live",
                "/tasks",
                "/creators",
                "/settings/appearance",
                "/settings/providers",
            }
            or (path.startswith("/live/") and path.count("/") == 2)
            or (path.startswith("/tasks/") and path.count("/") == 2)
        ):
            route.fulfill(path=bundle / "index.html")
            return
        if path.startswith("/assets/"):
            asset = (bundle / path[1:]).resolve()
            if asset.is_relative_to(bundle) and asset.is_file():
                route.fulfill(path=asset)
            else:
                errors.append("缺少资源 " + path)
                route.fulfill(status=404)
            return
        if path in {"/favicon.ico", "/favicon.svg", "/api/v1/stream"}:
            route.fulfill(status=204)
            return
        if path == "/api/v1/auth-sessions/verification":
            route.fulfill(body="null", content_type="application/json")
            return
        if path == "/api/v1/session":
            route.fulfill(json=fixtures["sessionFixture"])
        elif path == "/api/v1/health":
            route.fulfill(json=fixtures["healthFixture"])
        elif path == "/api/v1/snapshot":
            route.fulfill(json=fixtures["snapshotFixture"])
        elif path == "/api/v1/fake/credentials":
            route.fulfill(json=fixtures["credentialPageFixture"])
        elif path in CONFIG_STATUS_API:
            route.fulfill(json=CONFIG_STATUS_API[path])
        elif path == "/api/v1/external-services":
            route.fulfill(json=fixtures["externalServicesFixture"])
        elif path == "/api/v1/live-monitors":
            route.fulfill(json={"items": state["monitors"]})
        elif path == "/api/v1/live-sessions":
            state["live_queries"].append(parsed.query)
            if q:
                if q in {"远端年度", "远端"}:
                    items = [state["remote"]]
                else:
                    items = [
                        item for item in state["sessions"] if contains_query(item, q)
                    ]
            elif state["large_history"]:
                items = state["sessions"]
            else:
                items = state["sessions"]
            route.fulfill(json={"items": items, "next_cursor": None})
        elif path.startswith("/api/v1/live-sessions/") and path.endswith("/playback"):
            session_id = path.split("/")[4]
            route.fulfill(json={"session_id": session_id, "items": []})
        elif path.startswith("/api/v1/live-sessions/") and path.count("/") == 4:
            session_id = path.split("/")[-1]
            if session_id == "perf-live":
                route.fulfill(
                    json={
                        **state["detail"],
                        "id": "perf-live",
                        "content_id": "perf-content",
                    }
                )
            else:
                route.fulfill(json=state["detail"])
        elif path.startswith("/api/v1/contents/") and path.endswith("/transcript"):
            content = path.split("/")[4]
            if content == "perf-content":
                route.fulfill(json={"items": segments(4000), "next_cursor": None})
            else:
                route.fulfill(json={"items": segments(80), "next_cursor": None})
        elif path.startswith("/api/v1/contents/") and path.endswith(
            ("/timeline", "/live-summary")
        ):
            route.fulfill(status=204)
        elif path == "/api/v1/tasks":
            state["task_queries"].append(q)
            active_states = set(query.get("states", [""])[0].split(",")) - {""}
            if not q:
                items = state["tasks"]
            elif q in {"运行", "运行中"}:
                items = [state["tasks"][0]]
            else:
                items = [item for item in state["tasks"] if contains_query(item, q)]
            if active_states:
                items = [item for item in items if item["state"] in active_states]
            total_count = len(items)
            limit = int(query.get("limit", ["25"])[0])
            route.fulfill(
                json={
                    "items": items[:limit],
                    "total_count": total_count,
                    "next_cursor": None,
                }
            )
        elif path.startswith("/api/v1/tasks/") and path.endswith("/attempts"):
            route.fulfill(json={"items": [], "next_cursor": None})
        elif path.startswith("/api/v1/tasks/") and path.count("/") == 4:
            task_id = path.split("/")[-1]
            item = next(
                (task for task in state["tasks"] if task["id"] == task_id), None
            )
            if item:
                route.fulfill(json=item)
            else:
                route.fulfill(status=404)
        elif path == "/api/v1/creators":
            items = (
                [state["creator"]]
                if not q or contains_query(state["creator"], q)
                else []
            )
            route.fulfill(
                json={
                    "items": items,
                    "accounts": [state["account"]] if items else [],
                    "next_cursor": None,
                }
            )
        elif path.startswith("/api/v1/accounts/") and path.endswith("/avatar"):
            route.fulfill(status=204)
        else:
            errors.append("未处理 GET " + path)
            route.fulfill(status=404)

    context.route("**/*", intercept)
    metrics: dict[str, object] = {}

    if dates_only:
        # 保留 TZDate 依赖的原生 Date 构造器，只固定当前时间。洛杉矶仍是 20 日。
        page.add_init_script("Date.now = () => Date.parse('2026-12-20T16:30:00Z')")
    page.goto(ORIGIN + "/")
    overview = page.get_by_test_id("overview-page")
    expect(overview).to_be_visible()
    expect(overview.get_by_role("link").first).to_be_visible()
    overview.get_by_role("button", name="日期范围筛选").click()
    page.get_by_label("开始日期").fill("2026-12-17")
    page.get_by_label("结束日期").fill("2026-12-17")
    with page.expect_request("**/api/v1/live-sessions?*from=*") as request:
        page.get_by_role("dialog", name="日期范围筛选").get_by_role(
            "button", name="应用"
        ).click()
    dates = parse_qs(urlsplit(request.value.url).query)
    assert dates["from"] == ["2026-12-16T16:00:00.000Z"]
    assert dates["to"] == ["2026-12-17T16:00:00.000Z"]

    expect(overview.get_by_role("searchbox")).to_have_count(0)
    assert all("q" not in parse_qs(query) for query in state["live_queries"])
    page.get_by_role("button", name="清空日期范围").click()
    if dates_only:
        check_calendar(page, bundle)
        assert not errors, errors
        context.close()
        return {"日期筛选": "1440、768、390、320px 通过"}
    overview.get_by_role("group", name="筛选直播平台").get_by_role(
        "button", name="B站"
    ).click()
    expect(overview.locator(f'a[href="/live/{uuidish("f", 1)}"]')).to_be_visible()
    page.wait_for_timeout(260)
    workspace = page.locator("#app-workspace")
    workspace.evaluate(
        "n => { n.scrollTop = 220; n.dispatchEvent(new Event('scroll', {bubbles:true})); }"
    )
    page.wait_for_timeout(180)
    saved_top = workspace.evaluate("n => n.scrollTop")
    assert saved_top > 0

    nav = page.get_by_role("navigation", name="主导航")
    nav.get_by_role("button", name="任务中心").click()
    tasks = page.get_by_test_id("tasks-page")
    expect(tasks).to_be_visible()
    tasks.get_by_label("搜索任务").fill("运行中")
    page.wait_for_timeout(300)
    assert "运行中" in state["task_queries"]
    expect(tasks.get_by_role("link").filter(has_text="运行时模拟任务")).to_be_visible()
    nav.get_by_role("button", name="总览").click()
    expect(
        page.get_by_role("group", name="筛选直播平台").get_by_role("button", name="B站")
    ).to_have_attribute("aria-pressed", "true")
    expect(workspace).to_have_js_property("scrollTop", saved_top)
    nav.get_by_role("button", name="任务中心").click()
    expect(page.get_by_test_id("tasks-page").get_by_label("搜索任务")).to_have_value(
        "运行中"
    )

    running_task = state["tasks"][0]
    page.goto(ORIGIN + "/tasks/" + running_task["id"])
    detail = page.get_by_test_id("task-detail-page")
    expect(detail).to_be_visible()
    detail_header = detail.locator("header").first
    expect(detail_header.get_by_text("运行中 · 已暂停")).to_be_visible()
    expect(detail_header.get_by_text("已暂停", exact=True)).to_have_count(0)
    summary = page.get_by_role("region", name="执行概况")
    status = page.get_by_role("region", name="任务状态")
    progress = status.get_by_role("progressbar")
    expect(progress).to_have_attribute("aria-valuenow", "42")
    card_box = summary.bounding_box()
    status_box = status.bounding_box()
    expect(page.get_by_text("执行步骤", exact=True)).to_be_hidden()
    assert status_box and card_box
    assert abs(status_box["width"] - card_box["width"]) < 2
    assert status_box["y"] + status_box["height"] <= card_box["y"]
    expect(page.get_by_role("region", name="实际处理结果")).to_have_count(0)
    for label in ("尝试次数", "最近更新"):
        expect(summary.get_by_text(label, exact=True)).to_be_visible()
    expect(summary.get_by_text("可调度时间")).to_have_count(0)
    metrics["task_row_gap_px"] = round(
        card_box["y"] - status_box["y"] - status_box["height"], 1
    )

    page.goto(ORIGIN + "/tasks/" + state["tasks"][2]["id"])
    result = page.get_by_role("region", name="实际处理结果")
    expect(result.get_by_text("今日关注上证指数。", exact=True)).to_be_visible()
    result.get_by_role("button", name="已采纳 1 处修改").click()
    expect(result.get_by_text("上正指数", exact=True)).to_be_visible()
    expect(result.get_by_text("上证指数", exact=True)).to_be_visible()
    expect(page.get_by_role("progressbar")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    page.goto(ORIGIN + "/tasks/" + state["tasks"][3]["id"])
    expect(result.get_by_text("未发生修改")).to_be_visible()
    expect(result.get_by_text("继续观察量能变化。", exact=True)).to_have_count(1)
    page.goto(ORIGIN + "/tasks")
    page.get_by_label("搜索任务").fill("")
    row = page.locator(f'a[href="/tasks/{state["tasks"][3]["id"]}"]')
    expect(row.get_by_text("继续观察量能变化。", exact=True)).to_be_visible()
    expect(row.locator("span.sr-only").filter(has_text="逐字稿校对")).to_have_count(1)
    expect(row.get_by_text("100%", exact=True)).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")

    page.get_by_test_id("global-search-trigger").click()
    dialog = page.get_by_role("dialog", name="全局搜索")
    dialog.get_by_label("全局搜索关键词").fill("海风")
    expect(dialog.get_by_role("button", name="海风说财经")).to_be_visible()
    sessions = dialog.get_by_role("region", name="直播场次", exact=True)
    expect(sessions.get_by_role("button", name="年度策略复盘")).to_be_visible()
    tasks_found = dialog.get_by_role("region", name="任务", exact=True)
    expect(tasks_found.get_by_role("button", name="年度策略复盘")).to_have_count(2)
    dialog.get_by_label("全局搜索关键词").fill("运行")
    expect(dialog.get_by_role("button", name="运行时模拟任务")).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog.get_by_label("全局搜索关键词")).to_have_value("")
    expect(dialog.get_by_label("全局搜索关键词")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    page.goto(ORIGIN + "/live")
    live = page.get_by_role("region", name="全部直播记录")
    expect(live.get_by_role("link").filter(has_text="正在直播场次")).to_be_visible()
    monitor_id = state["monitors"][0]["account_id"]
    status = page.get_by_test_id("monitor-status-" + monitor_id)
    expect(status).to_have_text("检测暂停")
    expect(status).not_to_contain_text("状态未知")
    expect(page.get_by_test_id("monitor-details-" + monitor_id)).to_have_count(0)
    expect(live).not_to_contain_text("检查连接")
    expect(live).not_to_contain_text("重新开启")
    expect(live).not_to_contain_text("检查监控设置")
    expect(live).not_to_contain_text("后重试")
    expect(live).not_to_contain_text("最近成功检测")
    expect(status).to_have_css("border-top-width", "1px")
    expect(live.get_by_role("button", name="处理授权")).to_have_count(0)
    live.get_by_role("button", name="录制异常", exact=True).click()
    expect(live.get_by_role("link").filter(has_text="等待下播场次")).to_be_visible()
    expect(live.get_by_role("link").filter(has_text="正在直播场次")).to_have_count(0)
    live.get_by_role("button", name="已停止跟踪", exact=True).click()
    expect(live.get_by_role("link").filter(has_text="停止跟踪场次")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")

    detail_id = state["detail"]["id"]
    page.goto(ORIGIN + "/live/" + detail_id)
    expect(page.get_by_label("逐字稿分片")).to_be_visible()
    expect(page.get_by_role("article")).to_have_count(80)
    separator = page.get_by_role("separator", name="调整逐字稿与播放器宽度")
    expect(separator).to_be_visible()
    reading = page.locator("[data-reading-panel]")
    before = reading.bounding_box()
    sep_box = separator.bounding_box()
    assert before
    expect(separator).to_have_attribute("aria-valuenow", "58")
    assert (
        abs(
            before["width"]
            - 0.58 * reading.evaluate("n => n.parentElement.clientWidth")
        )
        < 2
    )
    expect(page.get_by_role("region", name="AI 问答")).to_have_count(0)
    assert sep_box
    expect(separator.get_by_test_id("split-divider-line")).to_have_count(0)
    handle = separator.get_by_test_id("split-divider-handle")
    expect(handle).to_have_count(1)
    bars = handle.get_by_test_id("split-divider-bar")
    expect(bars).to_have_count(2)
    handle_box = handle.bounding_box()
    assert handle_box
    assert 15 <= handle_box["width"] <= 17, handle_box
    assert 31 <= handle_box["height"] <= 33, handle_box
    assert (
        abs(handle_box["x"] + handle_box["width"] / 2 - (before["x"] + before["width"]))
        < 1
    )
    assert (
        abs(
            handle_box["y"]
            + handle_box["height"] / 2
            - (before["y"] + before["height"] / 2)
        )
        < 1
    )
    handle_style = handle.evaluate(
        """n => ({background: getComputedStyle(n).backgroundColor,
        border: getComputedStyle(n).borderTopWidth,
        radius: parseFloat(getComputedStyle(n).borderRadius)})"""
    )
    assert handle_style["background"] == "rgb(255, 255, 255)", handle_style
    assert handle_style["border"] == "1px", handle_style
    assert handle_style["radius"] >= handle_box["height"] / 2, handle_style
    for index in range(2):
        bar_box = bars.nth(index).bounding_box()
        assert bar_box
        assert 1.5 <= bar_box["width"] <= 2.5, bar_box
        assert 11 <= bar_box["height"] <= 13, bar_box
    metrics["split_handle_px"] = [
        round(handle_box["width"], 1),
        round(handle_box["height"], 1),
    ]
    page.mouse.move(
        handle_box["x"] + handle_box["width"] / 2,
        handle_box["y"] + handle_box["height"] / 2,
    )
    page.mouse.down()
    page.mouse.move(
        handle_box["x"] + handle_box["width"] / 2 + 90,
        handle_box["y"] + handle_box["height"] / 2,
        steps=8,
    )
    page.mouse.up()
    after = reading.bounding_box()
    assert after
    assert after["width"] > before["width"] + 45, (before, after)
    separator.focus()
    before_value = int(separator.get_attribute("aria-valuenow"))
    page.keyboard.press("ArrowLeft")
    assert int(separator.get_attribute("aria-valuenow")) == before_value - 2
    page.keyboard.press("Home")
    assert abs(reading.bounding_box()["width"] - before["width"]) < 3
    separator.focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    assert int(separator.get_attribute("aria-valuenow")) == 62
    remembered = reading.bounding_box()["width"]
    page.set_viewport_size({"width": 390, "height": 844})
    expect(separator).to_be_hidden()
    page.set_viewport_size({"width": 1440, "height": 700})
    expect(separator).to_be_visible()
    expect(separator).to_have_attribute("aria-valuenow", "62")
    assert abs(reading.bounding_box()["width"] - remembered) < 3
    page.reload()
    expect(page.get_by_label("逐字稿分片")).to_be_visible()
    page.wait_for_timeout(100)
    assert (
        abs(page.locator("[data-reading-panel]").bounding_box()["width"] - remembered)
        < 3
    )

    page.goto(ORIGIN + "/settings/appearance")
    settings = page.get_by_role("navigation", name="设置分区")
    expect(settings.get_by_role("link", name="密钥与服务")).to_have_attribute(
        "aria-current", "page"
    )
    expect(settings.get_by_role("link", name="外观")).to_have_count(0)
    page.get_by_role("group", name="界面主题").get_by_role(
        "button", name="深色主题"
    ).click()
    expect(page.locator("html")).to_have_class("dark")
    expect(page.get_by_text("界面密度", exact=True)).to_have_count(0)
    page.reload()
    expect(settings).to_be_visible()
    expect(page.locator("html")).to_have_class("dark")
    assert page.locator("html").get_attribute("data-density") is None
    page.evaluate(
        """() => {
            const saved = JSON.parse(localStorage.getItem('finintel-layout-v1'));
            saved.state.viewStates = {};
            localStorage.setItem('finintel-layout-v1', JSON.stringify(saved));
        }"""
    )
    page.reload()
    expect(settings).to_be_visible()
    expect(page.locator("html")).to_have_class("dark")
    assert page.locator("html").get_attribute("data-density") is None
    loaded_chunks: set[str] = set()
    for path in ["/", "/live", "/tasks", "/creators", "/settings/providers"]:
        page.goto(ORIGIN + path)
        page.wait_for_timeout(150)
        assert page.locator("html").evaluate("n => n.classList.contains('dark')")
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth"), (
            path
        )
        resources = page.evaluate(
            """() => performance.getEntriesByType('resource').map(e => e.name.split('/').pop())"""
        )
        loaded_chunks.update(
            name for name in resources if name and name.endswith(".js")
        )
    metrics["lazy_chunks"] = sorted(loaded_chunks)

    state["performance"] = True
    started = time.monotonic()
    page.goto(ORIGIN + "/live/perf-live")
    page.wait_for_function(
        "document.querySelectorAll('[aria-label=\"逐字稿分片\"] article').length >= 4000",
        timeout=30_000,
    )
    metrics["long_transcript_ms"] = round((time.monotonic() - started) * 1000)
    metrics["long_transcript_dom"] = page.evaluate(
        "document.getElementsByTagName('*').length"
    )
    started = time.monotonic()
    page.get_by_label("搜索整场逐字稿").fill("性能尾段")
    transcript = page.get_by_label("逐字稿分片")
    expect(transcript.get_by_role("article")).to_have_count(4000)
    expect(transcript.locator("mark[data-active-search-hit]")).to_have_text("性能尾段")
    expect(transcript.locator("mark")).to_have_count(1)
    metrics["long_transcript_search_ms"] = round((time.monotonic() - started) * 1000)
    metrics["long_transcript_marks"] = page.locator("mark").count()

    state["performance"] = False
    state["large_history"] = True
    started = time.monotonic()
    page.goto(ORIGIN + "/live")
    page.wait_for_function(
        'document.querySelectorAll(\'[aria-label="全部直播记录"] a[id^="live-row-"]\')'
        ".length >= 29",
        timeout=15_000,
    )
    metrics["large_history_ms"] = round((time.monotonic() - started) * 1000)
    metrics["large_history_rows"] = page.locator('[id^="live-row-"]').count()

    metrics["errors"] = errors
    assert not errors, errors
    context.close()

    mobile = browser.new_context(
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        service_workers="block",
    )
    mobile.route("**/*", intercept)
    mobile_page = mobile.new_page()
    mobile_page.set_default_timeout(12_000)
    mobile_page.on("pageerror", lambda exc: errors.append(str(exc)))
    mobile_page.goto(ORIGIN + "/settings/appearance")
    expect(mobile_page.get_by_role("navigation", name="设置分区")).to_be_visible()
    menu = mobile_page.get_by_role("button", name="打开导航")
    drawer = mobile_page.get_by_role("dialog", name="FinIntel 导航")
    content_group = drawer.get_by_role("button", name="财经情报")
    content = drawer.get_by_role("button", name="情报中心")
    menu.click()
    expect(content_group).to_have_count(0)
    drawer.get_by_role("button", name="显示规划中页面").click()
    expect(content_group).to_have_attribute("aria-expanded", "false")
    expect(content).to_be_hidden()
    content_group.click()
    expect(content).to_be_visible()
    mobile_page.reload()
    menu.click()
    expect(content_group).to_have_attribute("aria-expanded", "true")
    expect(content).to_be_visible()
    drawer.get_by_role("button", name="任务中心").click()
    expect(drawer).to_be_hidden()
    expect(mobile_page.get_by_test_id("tasks-page")).to_be_visible()
    mobile_page.get_by_role("group", name="界面主题").get_by_role(
        "button", name="深色主题"
    ).click()
    for path, ready in [
        ("/", "overview-page"),
        ("/live", None),
        ("/tasks", "tasks-page"),
        ("/creators", None),
        ("/settings/providers", None),
    ]:
        mobile_page.goto(ORIGIN + path)
        if ready:
            expect(mobile_page.get_by_test_id(ready)).to_be_visible()
        else:
            mobile_page.wait_for_timeout(250)
        assert mobile_page.evaluate(
            "document.documentElement.scrollWidth === innerWidth"
        ), path
        assert mobile_page.locator("html").evaluate(
            "n => n.classList.contains('dark')"
        ), path
    mobile_page.goto(ORIGIN + "/tasks/" + state["tasks"][2]["id"])
    mobile_result = mobile_page.get_by_role("region", name="实际处理结果")
    expect(mobile_result.get_by_text("今日关注上证指数。", exact=True)).to_be_visible()
    assert mobile_page.evaluate("document.documentElement.scrollWidth === innerWidth")
    mobile_page.goto(ORIGIN + "/live/" + detail_id)
    expect(mobile_page.get_by_label("逐字稿分片")).to_be_visible()
    expect(
        mobile_page.get_by_role("separator", name="调整逐字稿与播放器宽度")
    ).to_be_hidden()
    assert mobile_page.evaluate("document.documentElement.scrollWidth === innerWidth")
    mobile.close()

    errors_out = list(errors)
    metrics["errors"] = errors_out
    assert not errors_out, errors_out
    return metrics


if __name__ == "__main__":
    require_local_browser()
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            result = run_checks(browser, bundle, "--date-range" in sys.argv[2:])
            print(json.dumps(result, ensure_ascii=False, indent=2))
        finally:
            browser.close()
