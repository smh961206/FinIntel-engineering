"""使用 pnpm build 生成的静态资源和合成接口响应验证任务列表。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import expect, sync_playwright
from sticky_checks import check_columns

web = Path(__file__).resolve().parents[1]
bundle = Path(os.environ.get("FININTEL_UI_BUNDLE", web / "dist")).resolve()
fixtures = json.loads(
    subprocess.check_output(
        [
            "node",
            "--experimental-strip-types",
            "-e",
            'import("./src/test/fixtures.ts").then(x=>console.log(JSON.stringify(x)))',
        ],
        cwd=web,
    )
)


def task(index, kind="live_segment.correct"):
    return {
        **fixtures["taskFixture"],
        "id": f"{index:08d}-0000-4000-8000-000000000101",
        "kind": kind,
        "content_id": "00000000-0000-4000-8000-000000000301",
        "state": "SUCCESS" if index != 4 else "RUNNING",
        "progress": 1 if index != 4 else 0.72,
        "context": {
            "content_title": "盘后复盘与下周市场展望",
            "creator_name": "海风财经",
            "platform": "douyin",
            "live_session_id": "00000000-0000-4000-8000-000000000401",
            "scope": f"第 1 段 · 分片 #{58 - index} · 00:{29 - index}:31.779–00:{30 - index}:01.789",
            "result_preview": [
                "先看今天的指数走势，再讨论板块轮动和成交量的变化。今天早盘的几次回调都值得回看。",
                "回看上午的分时图，成交量主要集中在开盘后的半个小时。",
                "我把这两个板块过去一周的走势放在一起，大家可以看一下。",
                None,
                "接下来我们看第二张图。",
                "先把这段时间的成交数据按天列出来。",
            ][index - 1],
            "result_summary": (
                "采纳 2 处校对修改" if index == 2 else "采纳 0 处校对修改"
            )
            if index != 4 and kind.endswith("correct")
            else None,
            "bills": [
                {
                    "currency": "CNY",
                    "amount": "0.00000001",
                    "tokens": 12000,
                    "estimated": False,
                    "pending": False,
                    "unknown": True,
                }
            ]
            if index == 2
            else [],
            "simulated": False,
        },
    }


def verify(browser, width: int, height: int) -> None:
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        is_mobile=width < 700,
        has_touch=width < 700,
        reduced_motion="reduce",
    )
    items = [task(i) for i in range(1, 6)] + [task(6, "live_segment.asr")]
    items[2].update(
        state="FAILED",
        attempt_no=2,
        progress=None,
        reason="音频分片不可用",
        missing_inputs=["分片 #55"],
    )
    items[2]["context"].update(result_preview=None, result_summary=None)
    items[3].update(attempt_no=1)
    items[4].update(
        state="RETRY_WAITING", attempt_no=2, progress=None, reason="转写服务超时"
    )
    items[4]["context"].update(result_preview=None, result_summary=None)
    live_session = "e00d2405-8ae3-4e09-bfe5-8f63931c115e"
    live_origin = {
        "id": live_session,
        "creator_id": "00000000-0000-4000-8000-000000000501",
        "creator_name": "海风说财经",
        "platform_nickname": "海风财经号",
        "title": "盘后复盘与下周市场展望",
        "content_id": "00000000-0000-4000-8000-000000000502",
        "platform": "douyin",
        "platform_state": "LIVE",
        "session_state": "ACTIVE",
        "recording_state": "RECORDING",
        "ai_state": "UNKNOWN",
        "started_at": "2026-12-18T03:00:00Z",
        "ended_at": None,
        "recorded_ms": 360000,
        "lag_ms": None,
        "revision": 1,
        "detected_at": "2026-12-18T02:59:00Z",
    }
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {"items": [], "accounts": [], "next_cursor": None},
        "/api/v1/tasks": {
            "items": items,
            "next_cursor": "next",
            "total_count": 26,
        },
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/live-sessions": {
            "items": [
                live_origin,
                {**live_origin, "id": "f" + live_session[1:], "platform": "bilibili"},
            ],
            "next_cursor": None,
        },
        **CONFIG_STATUS_API,
    }
    errors = []
    fail_next = True

    def intercept(route):
        nonlocal fail_next
        path = urlsplit(route.request.url).path
        if urlsplit(route.request.url).netloc != "tasks.invalid":
            route.abort()
            return
        if path == "/tasks" or path.startswith("/tasks/"):
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif (
            path == "/api/v1/tasks"
            and "created_from=" in urlsplit(route.request.url).query
        ):
            params = parse_qs(urlsplit(route.request.url).query)
            assert (
                params.get("include_summary") == ["true"] and "created_before" in params
            )
            focused = params.get("focus") == ["attention"]
            sample = [{**items[2], "state": "FAILED"}]
            if not focused:
                sample.append({**items[0], "state": "RUNNING"})
            route.fulfill(
                json={
                    "items": sample,
                    "total_count": len(sample),
                    "next_cursor": None,
                    "summary": {
                        "active": 1,
                        "waiting": 0,
                        "attention": 1,
                        "partial": 0,
                        "completed_today": 0,
                        "recovered": 3,
                        "reconciling": 1,
                        "billing_pending": 1,
                        "delivered_pending": 0,
                    },
                }
            )
        elif path == "/api/v1/tasks" and (
            "kind=live_segment.asr" in urlsplit(route.request.url).query
            or "live_session_id=" in urlsplit(route.request.url).query
        ):
            params = parse_qs(urlsplit(route.request.url).query)
            row = {
                **items[-1],
                "state": params.get("state", params.get("states", ["SUCCESS"]))[
                    0
                ].split(",")[0],
            }
            if "live_session_id" in params:
                row["context"] = {
                    **row["context"],
                    "live_session_id": live_session,
                    "sequence": 12,
                    "scope": "分片 #12",
                }
            route.fulfill(json={"items": [row], "total_count": 1, "next_cursor": None})
        elif path == "/api/v1/tasks" and "kinds=" in urlsplit(route.request.url).query:
            route.fulfill(json={"items": items, "total_count": 6, "next_cursor": None})
        elif (
            path == "/api/v1/tasks"
            and "cursor=next" in urlsplit(route.request.url).query
        ):
            if fail_next:
                route.fulfill(status=400, json={"detail": "分页失败"})
            else:
                route.fulfill(
                    json={
                        "items": [
                            {**task(1), "id": "00000009-0000-4000-8000-000000000101"}
                        ],
                        "total_count": 26,
                        "next_cursor": None,
                    }
                )
        elif path.startswith("/api/v1/live-sessions/"):
            session_id = path.rsplit("/", 1)[-1]
            route.fulfill(json={**live_origin, "id": session_id})
        elif path in api:
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream" or path.startswith("/api/v1/external-services"):
            route.fulfill(status=204)
        elif path in ["/favicon.ico", "/favicon.svg"]:
            route.fulfill(status=404)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    page.goto("https://tasks.invalid/tasks")
    for opener in (
        page.get_by_role("button", name="新建模拟任务"),
        page.get_by_test_id("platform-auth-trigger"),
    ):
        opener.click()
        sheet = page.locator(".fi-sheet-right")
        expect(sheet).to_be_visible()
        page.keyboard.press("Escape")
        expect(sheet).to_have_count(0)
        expect(opener).to_be_focused()
    panel = page.get_by_test_id("tasks-page")
    rows = panel.get_by_role("link")
    content_group = panel.get_by_role("button").filter(has_text="2 类任务")
    expect(content_group).to_contain_text("本页 6 条")
    expect(rows).to_have_count(6)
    # 混合组保留每行的类型与短编号，场次和平台在组头只显示一次。
    expect(rows.first.get_by_text("逐字稿校对", exact=True)).to_be_visible()
    expect(rows.last.get_by_text("直播转写", exact=True)).to_be_visible()
    expect(rows.first).to_contain_text("盘后复盘与下周市场展望")
    expect(rows.first.get_by_title("盘后复盘与下周市场展望", exact=True)).to_have_count(
        0
    )
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"tasks-content-{width}.png")
    content_group.click()
    expect(rows).to_have_count(0)
    panel.get_by_role("button", name="按类型", exact=True).click()
    group = panel.get_by_role("button", name="逐字稿校对", exact=False)
    expect(group).to_contain_text("本页 5 条")
    expect(group).to_contain_text("已完成 1")
    expect(group).to_contain_text("待对账 1")
    expect(group).to_contain_text("有修改 1 条")
    expect(group).to_contain_text("失败 1")
    expect(group).to_contain_text("重试等待 1")
    expect(group).to_contain_text("运行中 1")
    expect(rows).to_have_count(6)

    def check_layout():
        expect(rows.first).to_contain_text("#00000001")
        expect(
            rows.first.locator('span[title="00000001-0000-4000-8000-000000000101"]')
        ).to_have_text("#00000001")
        expect(rows.nth(1)).to_contain_text("<¥0.0001 · 待对账")
        expect(rows.nth(1)).to_contain_text("用量 12,000 Token")
        expect(rows.first).not_to_contain_text("费用")
        expect(rows.nth(2)).to_contain_text("音频分片不可用")
        expect(rows.nth(2)).to_contain_text("缺失输入：分片 #55")
        assert (
            rows.nth(2)
            .get_by_text("音频分片不可用", exact=False)
            .evaluate("el => el.scrollHeight <= el.clientHeight + 1")
        )
        expect(rows.nth(3)).to_contain_text("72%")
        expect(rows.nth(4)).to_contain_text("最早重试")
        expect(rows.nth(4)).to_contain_text("转写服务超时")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert rows.evaluate_all(
            """items => items.every(el => el.scrollWidth <= el.clientWidth + 1)"""
        )
        time_range = rows.first.get_by_text("28:31 – 29:01", exact=False)
        expect(time_range.first).to_be_visible()
        assert time_range.first.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        if width >= 1280:
            assert rows.first.evaluate("el => el.offsetHeight <= 92")
            assert rows.first.locator("time").evaluate("""el => {
              const label = [...el.closest("section").querySelectorAll('[aria-hidden="true"] span')]
                .find(n => n.textContent === "最近更新");
              return Math.abs(label.getBoundingClientRect().left - el.getBoundingClientRect().left) < 1;
            }""")

    check_layout()
    if width >= 1280:
        check_columns(panel.locator(".column-heading").first)
    toolbar = panel.locator(".list-toolbar").filter(has=page.get_by_label("搜索任务"))
    if width >= 1280:
        assert toolbar.evaluate("""bar => {
          const controls = ["任务视图", "状态筛选", "任务类型筛选", "搜索任务"]
            .map(label => bar.querySelector(`[aria-label="${label}"]`).getBoundingClientRect());
          return controls.every((rect, i) => i === 0 ||
            (controls[i - 1].right < rect.left && Math.abs(rect.top - controls[0].top) < 1));
        }""")
    if width in (320, 390):
        states = toolbar.get_by_role("group", name="状态筛选")
        assert states.get_by_role("button").evaluate_all(
            """items => items.length === 5 && items.every(el =>
            el.offsetTop === items[0].offsetTop && el.clientWidth >= 44 &&
            el.scrollWidth <= el.clientWidth + 1)"""
        )
        assert toolbar.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        search = toolbar.get_by_label("搜索任务")
        kind = toolbar.get_by_label("任务类型筛选")
        assert abs(search.bounding_box()["y"] - kind.bounding_box()["y"]) < 2
        footer = panel.get_by_role("navigation", name="分页")
        badge = rows.first.get_by_text("已完成", exact=True).bounding_box()
        assert badge["y"] + badge["height"] <= footer.bounding_box()["y"]
        if width == 390:
            first = rows.first.bounding_box()
            assert first["y"] + first["height"] < footer.bounding_box()["y"]
    # 临时加长列表，分别验证吸顶和矮屏退回自然滚动。
    assert toolbar.evaluate("""bar => {
      const workspace = document.getElementById("app-workspace");
      const spacer = document.createElement("div");
      spacer.style.height = "150vh";
      bar.after(spacer);
      const top = bar.getBoundingClientRect().top;
      const sticky = bar.offsetHeight <= workspace.clientHeight * 0.4;
      const start = workspace.scrollTop;
      workspace.scrollTop = 400;
      const expected = sticky ? workspace.getBoundingClientRect().top : top - (workspace.scrollTop - start);
      const delta = bar.getBoundingClientRect().top - expected;
      const footer = bar.parentElement.querySelector('[data-list-pagination]');
      const bottom = workspace.getBoundingClientRect().bottom - footer.getBoundingClientRect().bottom;
      workspace.scrollTop = 0;
      spacer.remove();
      return getComputedStyle(bar).position === (sticky ? "sticky" : "static") &&
        Math.abs(delta) < 1 && Math.abs(bottom) < 1;
    }""")
    page.set_viewport_size({"width": width, "height": 400})
    expect(toolbar).to_have_css("position", "static")
    page.set_viewport_size({"width": width, "height": height})
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"tasks-{width}.png")
    group.click()
    expect(rows).to_have_count(1)
    panel.get_by_role("button", name="平铺").click()
    expect(rows).to_have_count(6)
    check_layout()
    if width >= 1280:
        check_columns(panel.locator(".column-heading").first)
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"flat-{width}.png")
    # 带全范围统计的平铺视图，排序与视图切换同排，历史统计按需展开。
    api["/api/v1/tasks"]["summary"] = {
        "active": 3,
        "waiting": 1,
        "attention": 2,
        "completed_today": 17,
        "partial": 0,
        "recovered": 5,
        "reconciling": 1,
        "billing_pending": 1,
    }
    page.reload()
    expect(panel.get_by_role("button", name="平铺")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(panel.get_by_role("button", name="全部统计")).to_have_attribute(
        "aria-expanded", "false"
    )
    expect(panel.get_by_role("heading", name="任务列表")).to_have_count(0)
    expect(panel.get_by_label("平铺排序")).to_have_value("created")
    assert panel.evaluate("""p => {
        const mid = label => {
            const box = p.querySelector('[aria-label="' + label + '"]').getBoundingClientRect();
            return box.top + box.height / 2;
        };
        return Math.abs(mid("任务视图") - mid("平铺排序")) < 2 && p.scrollWidth <= p.clientWidth + 1;
    }""")
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-center-{width}.png")
    panel.get_by_role("button", name="按类型").click()
    expect(group).to_have_attribute("aria-expanded", "false")
    group.click()
    expect(rows).to_have_count(6)
    pager = panel.get_by_role("navigation", name="分页")
    expect(pager).to_contain_text("第 1 / 2 页")
    expect(pager).not_to_contain_text("+")
    assert ("共 26 条" in pager.inner_text()) == (width >= 640)
    pager.get_by_role("button", name="下一页").click()
    expect(pager.get_by_text("下一页加载失败")).to_be_visible()
    expect(rows).to_have_count(6)
    fail_next = False
    pager.get_by_role("button", name="重试加载").click()
    expect(pager).to_contain_text("第 2 / 2 页")
    expect(rows).to_have_count(1)
    pager.get_by_role("button", name="上一页").click()
    expect(rows).to_have_count(6)
    panel.get_by_label("任务类型筛选").select_option("live")
    expect(rows).to_have_count(6)
    panel.get_by_label("任务类型筛选").select_option("live_segment.asr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("直播转写")

    panel.get_by_role("button", name="选择直播").click()
    choices = page.get_by_role("dialog", name="选择直播场次")
    expect(choices).to_be_visible()
    assert choices.evaluate("node => node.scrollWidth <= node.clientWidth")
    expect(choices.get_by_role("button", name="B站", exact=False)).to_be_visible()
    choices.get_by_label("搜索直播场次").fill("海风")
    choices.get_by_role("button", name="抖音", exact=False).click()
    expect(panel.get_by_role("region", name="选定的直播场次")).to_contain_text(
        "海风说财经"
    )
    expect(panel.get_by_label("任务类型筛选")).to_have_value("live_segment.asr")
    assert "picked=1" in page.url and "live_session_id=" + live_session in page.url
    assert "from=live" not in (rows.last.get_attribute("href") or "")
    panel.get_by_role("button", name="清除本场").click()
    expect(panel.get_by_role("button", name="选择直播")).to_be_visible()
    expect(panel.get_by_label("任务类型筛选")).to_have_value("live_segment.asr")
    assert "live_session_id" not in page.url

    # 旧状态只接受精确链接，常用筛选保持五项。
    page.goto(
        "https://tasks.invalid/tasks?live_session_id=" + live_session + "&state=partial"
    )
    expect(panel.get_by_role("link").filter(has_text="直播转写")).to_contain_text(
        "待核验"
    )
    expect(
        panel.get_by_role("group", name="状态筛选").get_by_role("button")
    ).to_have_count(5)
    page.goto(
        "https://tasks.invalid/tasks?live_session_id="
        + live_session
        + "&kind=live_segment.asr&state=failed&unrecovered=1&sequence=12"
    )
    origin = panel.get_by_role("region", name="来自直播的本场筛选")
    expect(origin).to_be_visible()
    expect(origin).to_contain_text("来自直播")
    expect(origin).to_contain_text("盘后复盘与下周市场展望")
    expect(origin).to_contain_text("抖音")
    expect(origin).to_contain_text("海风说财经")
    expect(origin).to_contain_text("直播中 · 录制中")
    expect(origin).to_contain_text("开播 2026/12/18 11:00")
    expect(origin).to_contain_text("#e00d2405")
    expect(origin).not_to_contain_text("本场直播 #e00d2405")
    expect(origin).to_contain_text("未恢复失败")
    expect(origin).to_contain_text("分片 #12")
    expect(origin.get_by_role("link", name="返回直播")).to_have_attribute(
        "href", "/live/" + live_session
    )
    expect(origin.get_by_role("button", name="清除本场")).to_be_visible()
    assert origin.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"tasks-live-{width}.png")
    controls = panel.get_by_role("group", name="状态筛选")
    for label, status in [
        ("进行中", "等待登记"),
        ("已取消", "已取消"),
        ("已完成", "已完成"),
    ]:
        controls.get_by_role("button", name=label, exact=True).click()
        expect(panel.get_by_role("link").filter(has_text="直播转写")).to_contain_text(
            status
        )
        expect(panel).not_to_contain_text("失败列表包含历史失败")
        expect(origin).not_to_contain_text("未恢复失败")
        assert "unrecovered" not in urlsplit(page.url).query
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(panel.get_by_role("link").filter(has_text="直播转写")).to_have_attribute(
        "href", f"/tasks/{items[-1]['id']}?from=live&live_session_id={live_session}"
    )
    panel.get_by_role("button", name="清除筛选", exact=True).click()
    expect(panel.get_by_label("任务类型筛选")).to_have_value("")
    expect(origin).to_contain_text("分片 #12")
    assert parse_qs(urlsplit(page.url).query) == {
        "live_session_id": [live_session],
        "sequence": ["12"],
    }
    more = panel.get_by_role("button", name="更多筛选")
    more.click()
    filters = page.get_by_role("dialog", name="更多筛选")
    if width < 640:
        # 即使减少动画已开启，第一帧也可能仍在过渡。
        filters.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        assert filters.evaluate(
            "el => Math.abs(el.getBoundingClientRect().bottom - innerHeight) < 2"
        )
    filters.get_by_role("combobox", name="任务状态").select_option("unrecovered")
    filters.get_by_role("combobox", name="任务类型").select_option("live_segment.asr")
    filters.get_by_role("button", name="平铺").click()
    filters.get_by_label("视图名称").fill("转写待核查")
    filters.get_by_role("button", name="保存视图").click()
    saved = filters.get_by_role("button", name="应用视图 转写待核查")
    expect(saved).to_contain_text("未恢复失败")
    assert filters.evaluate("""dialog => {
        const body = dialog.querySelector('[data-dialog-section="body"]');
        const box = dialog.getBoundingClientRect();
        return box.left >= 0 && box.right <= innerWidth && box.bottom <= innerHeight + 1
          && body.scrollWidth <= body.clientWidth + 1;
    }""")
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-views-{width}.png")
    page.keyboard.press("Escape")
    expect(more).to_be_focused()
    expect(panel.get_by_label("任务类型筛选")).to_have_value("")
    more.click()
    saved.click()
    expect(filters).to_have_count(0)
    expect(origin).to_contain_text("未恢复失败")
    expect(panel.get_by_role("button", name="平铺")).to_have_attribute(
        "aria-pressed", "true"
    )
    assert parse_qs(urlsplit(page.url).query) == {
        "live_session_id": [live_session],
        "sequence": ["12"],
        "kind": ["live_segment.asr"],
        "state": ["failed"],
        "unrecovered": ["1"],
    }
    search = panel.get_by_label("搜索任务")
    search.fill("转写")
    more.click()
    sequence = filters.get_by_label("本场分片")
    apply_filters = filters.get_by_role("button", name="应用筛选")
    expect(sequence).to_have_value("12")
    sequence.fill("2147483648")
    expect(apply_filters).to_be_disabled()
    expect(saved).to_be_disabled()
    expect(filters.get_by_role("alert")).to_contain_text("0～2147483647")
    page.keyboard.press("Escape")
    expect(origin).to_contain_text("分片 #12")
    more.click()
    expect(sequence).to_have_value("12")
    sequence.fill("0")
    apply_filters.click()
    expect(origin).to_contain_text("分片 #0")
    expect(search).to_have_value("转写")
    more.click()
    filters.get_by_role("button", name="清除分片").click()
    apply_filters.click()
    expect(origin).not_to_contain_text("分片 #0")
    expect(search).to_have_value("转写")
    assert parse_qs(urlsplit(page.url).query) == {
        "live_session_id": [live_session],
        "kind": ["live_segment.asr"],
        "state": ["failed"],
        "unrecovered": ["1"],
    }
    origin.get_by_role("button", name="恢复之前的筛选").click()
    expect(origin).to_have_count(0)
    expect(panel.get_by_label("任务类型筛选")).to_have_value("live_segment.asr")
    assert parse_qs(urlsplit(page.url).query) == {"kind": ["live_segment.asr"]}
    page.goto("https://tasks.invalid/tasks?live_session_id=" + live_session)
    expect(origin).to_be_visible()
    expect(panel.get_by_label("任务类型筛选")).to_have_value("")
    origin.get_by_role("button", name="清除本场").click()
    expect(origin).to_have_count(0)
    assert all(
        key not in urlsplit(page.url).query
        for key in ("live_session_id", "kind", "state", "unrecovered", "sequence")
    )
    expect(panel.get_by_label("任务类型筛选")).to_have_value("")
    more.click()
    filters.get_by_role("combobox", name="创建日期（北京时间）").select_option("today")
    apply_filters.click()
    summary = panel.get_by_role("region", name="任务状态统计")
    attention = summary.get_by_role("button").filter(has_text="需要处理")
    expect(attention).to_contain_text("1")
    more = summary.get_by_role("button", name="全部统计")
    expect(summary.get_by_text("已恢复", exact=True)).to_have_count(0)
    more.press("Enter")
    expect(summary.get_by_text("已恢复", exact=True)).to_be_visible()
    if width < 640:
        expect(
            summary.get_by_role("button").filter(has_text="今日完成")
        ).to_be_visible()
    summary.get_by_role("button", name="收起统计").click()
    expect(more).to_be_focused()
    expect(summary.get_by_text("已恢复", exact=True)).to_have_count(0)
    if width < 640:
        expect(summary.get_by_role("button").filter(has_text="今日完成")).to_be_hidden()
    expect(rows).to_have_count(2)
    attention.click()
    expect(attention).to_have_attribute("aria-pressed", "true")
    expect(rows).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert summary.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-summary-{width}.png")
    attention.click()
    expect(attention).to_have_attribute("aria-pressed", "false")
    expect(rows).to_have_count(2)
    if width in (390, 1280):
        # 同名长标题，按任务编号找回原行。桌面端刷新详情后重排，再从工作区标签返回。
        long_list = [
            {**task(1), "id": f"{i:08d}-0000-4000-8000-000000000102"} for i in range(25)
        ]
        for item in long_list:
            item["context"]["content_title"] *= 6
        target = long_list[16]
        href = "/tasks/" + target["id"]
        api["/api/v1/tasks"] = {
            "items": long_list,
            "total_count": 25,
            "next_cursor": None,
        }
        api["/api/v1" + href] = target
        api["/api/v1" + href + "/attempts"] = {
            "items": [],
            "next_cursor": None,
            "total_count": 0,
        }
        page.goto("https://tasks.invalid/tasks?state=done")
        view = "平铺" if width == 1280 else "按内容"
        panel.get_by_role("button", name=view, exact=True).click()
        if width == 390:
            # 上一轮已收起同一内容，主动展开后再从详情返回。
            panel.get_by_role("button").filter(has_text="本页 25 条").click()
        expect(rows).to_have_count(25)
        row = panel.locator(f'a[href="{href}"]')
        row.evaluate("el => el.scrollIntoView({block:'center'})")
        top = row.evaluate("el => el.getBoundingClientRect().top")
        assert page.locator("#app-workspace").evaluate("el => el.scrollTop") > height
        if width == 1280:
            row.press("Enter")
        else:
            row.click()
        detail = page.get_by_test_id("task-detail-page")
        expect(detail).to_be_visible()
        if width == 1280:
            long_list.insert(8, long_list.pop(16))
            page.reload()
            expect(detail).to_be_visible()
            page.get_by_role("tab", name="任务中心").click()
        else:
            page.go_back()
        expect(row).to_be_focused()
        expect(panel.get_by_role("button", name=view, exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        assert abs(row.evaluate("el => el.getBoundingClientRect().top") - top) <= 2
    assert not errors, errors
    print(f"{width}×{height} 任务分组、平铺、展开状态及布局通过")
    context.close()


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in [
                (1440, 900),
                (1280, 800),
                (1024, 768),
                (768, 1024),
                (390, 844),
                (320, 640),
            ]:
                verify(browser, width, height)
        finally:
            browser.close()
