"""首页沙箱浏览器验收，全部业务响应使用本地合成数据。"""

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://overview.invalid"


def key(index: int) -> str:
    return str(UUID(int=index, version=4))


def session(index: int, name: str, active: bool, date: str) -> dict[str, object]:
    return {
        "id": key(index),
        "content_id": key(index + 20),
        "creator_id": key(index + 40),
        "avatar_account_id": key(index + 59),
        "creator_name": f"博主{index}",
        "platform_nickname": f"{name}账号",
        "title": name,
        "platform": "douyin" if index % 2 else "bilibili",
        "platform_state": "LIVE" if active else "OFFLINE",
        "session_state": "ACTIVE" if active else "CLOSED",
        "recording_state": "RECORDING" if active else "STOPPED",
        "ai_state": "UNKNOWN",
        "started_at": date,
        "ended_at": None if active else date,
        "recorded_ms": 3600000,
        "lag_ms": None,
        "revision": 1,
        "detected_at": date,
    }


def verify(
    browser: Browser,
    bundle: Path,
    width: int,
    height: int,
    empty: bool,
    *,
    monitor_scroll: bool = False,
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=1,
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    errors: list[str] = []
    list_limits: list[str] = []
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
    active = [
        session(1, "海风说财经", True, "2026-12-18T03:00:00Z"),
        session(2, "投资研究笔记", True, "2026-12-18T02:00:00Z"),
        session(3, "深度市场观察", True, "2026-12-18T01:00:00Z"),
        session(4, "经济与产业观察", True, "2026-12-18T00:00:00Z"),
    ]
    history = [
        session(5, "市场研判", False, "2026-12-17T23:00:00Z"),
        session(6, "价值投资研究", False, "2026-12-17T15:00:00Z"),
        session(7, "宏观经济解读", False, "2026-12-16T12:00:00Z"),
    ]
    history[0].update(
        recording_state="FAILED", recording_stop_reason="FAILURE", ai_state="FAILED"
    )
    monitors = [
        {
            "account_id": row["avatar_account_id"],
            "creator_id": row["creator_id"],
            "name": row["creator_name"],
            "platform_nickname": row["platform_nickname"],
            "platform": row["platform"],
            "state": "LIVE",
            "reason": None,
        }
        for row in active
    ]
    monitors.append(
        {
            "account_id": key(100),
            "creator_id": key(101),
            "name": "未开播账号",
            "platform_nickname": "未开播账号",
            "platform": "douyin",
            "state": "OFFLINE",
            "reason": None,
        }
    )
    monitors.append(
        {
            "account_id": key(102),
            "creator_id": key(103),
            "name": "待确认场次",
            "platform_nickname": "候场平台昵称",
            "platform": "douyin",
            "state": "LIVE",
            "reason": None,
        }
    )
    tasks = [
        {
            "id": key(130 + index),
            "kind": "live.topics",
            "stage": None,
            "content_id": key(150),
            "context": {
                "content_title": "盘后复盘" if index == 0 else f"直播 {index}",
                "creator_name": "海风说财经",
                "platform": "douyin",
            },
            "state": "WAITING_AUTH" if index == 0 else "FAILED",
            "control": "none",
            "reason": None,
            "progress": 0.42 if index == 0 else None,
            "attempt_no": 1,
            "available_at": "2026-12-18T03:00:00Z",
            "updated_at": "2026-12-18T03:02:00Z",
            "revision": 1,
            "result_version_ids": [],
            "result_resource_url": None,
            "missing_inputs": [],
            "cancel_allowed": True,
        }
        for index in range(6)
    ]
    api = {
        "/api/v1/tasks": {
            "items": tasks[:3],
            "summary": {"active": 6, "attention": len(tasks)},
            "total_count": len(tasks),
            "next_cursor": "next",
        },
        "/api/v1/live-monitors": {"items": [] if empty else monitors},
        "/api/v1/live-sessions": {
            "items": [] if empty else active + history,
            "next_cursor": None,
        },
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/auth-sessions/verification": None,
        **CONFIG_STATUS_API,
        "/api/v1/external-services": {
            **fixtures["externalServicesFixture"],
            "budget": {
                **fixtures["externalServicesFixture"]["budget"],
                "day_spent": "3.2242058",
                "day_tokens": 12345,
                "day_audio_seconds": "3601",
                "month_spent": "21.17525165",
            },
        },
    }

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "overview.invalid" or route.request.method != "GET":
            errors.append("非预期请求")
            route.abort()
        elif path in {"/", "/live"}:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path in api:
            if path == "/api/v1/live-sessions":
                params = parse_qs(parsed.query)
                list_limits.extend(params.get("limit", []))
                if params.get("limit") == ["100"]:
                    if params.get("state") != ["ACTIVE"]:
                        errors.append("在播查询未限定进行中场次")
                    route.fulfill(json={"items": active, "next_cursor": None})
                    return
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream":
            route.fulfill(status=204)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    if monitor_scroll:
        monitors.extend(
            dict(monitors[0], account_id=key(i), creator_id=key(i + 50))
            for i in range(200, 214)
        )
        page.goto(ORIGIN + "/live")
        monitors_region = page.get_by_role("region", name="直播监控")
        badge = monitors_region.get_by_role("link").get_by_role("img").first
        expect(badge).to_be_visible()
        assert badge.evaluate("""badge => {
            const bar = badge.closest("section").querySelector(".list-toolbar");
            const panel = badge.closest("section");
            const main = getComputedStyle(panel).overflowY === "auto"
                ? panel : bar.closest("[data-workspace-scroll]");
            bar.scrollIntoView({block: "start", behavior: "instant"});
            const center = el => el.getBoundingClientRect().top + el.offsetHeight / 2;
            main.scrollTop += center(badge) - center(bar);
            const rect = badge.getBoundingClientRect();
            return bar.contains(document.elementFromPoint(
                rect.left + rect.width / 2, center(badge)
            ));
        }"""), "滚动后平台图标位置应由吸顶筛选栏接收点击"
        records = page.get_by_role("region", name="全部直播记录")
        expect(records.get_by_text("市场研判", exact=True).first).to_be_visible()
        if width == 1440:
            assert monitors_region.evaluate("""panel => {
                const workspace = panel.closest("[data-workspace-scroll]");
                const records = panel.nextElementSibling;
                const before = panel.scrollTop;
                records.scrollTop = 120;
                return before > 0 && records.scrollTop > 0 && panel.scrollTop === before
                    && workspace.scrollHeight <= workspace.clientHeight + 1;
            }"""), "双栏应独立滚动，工作区不应产生第三条滚动条"
            position = records.evaluate("el => el.scrollTop")
            monitors_region.get_by_role("button", name="下一页").click()
            expect(monitors_region.get_by_text("第 2", exact=False)).to_be_visible()
            assert monitors_region.evaluate("el => el.scrollTop") == 0
            assert records.evaluate("el => el.scrollTop") == position
            monitors_region.evaluate("el => el.scrollTop = 90")
            before = monitors_region.evaluate("el => el.scrollTop")
            records.get_by_role("button", name="进行中", exact=True).click()
            assert records.evaluate("el => el.scrollTop") == 0
            assert (
                before > 0 and monitors_region.evaluate("el => el.scrollTop") == before
            )
            page.set_viewport_size({"width": width, "height": 540})
            for region in (monitors_region, records):
                assert region.evaluate(
                    "el => getComputedStyle(el).overflowY === 'visible'"
                )
            assert records.evaluate("""el => {
                const workspace = el.closest("[data-workspace-scroll]");
                return workspace.scrollHeight > workspace.clientHeight;
            }""")
        else:
            assert monitors_region.evaluate(
                "el => el.closest('[data-workspace-scroll]').scrollTop > 0"
            )
        monitors_region.get_by_role("button", name="未开播", exact=True).click()
        expect(monitors_region.get_by_text("未开播账号", exact=True)).to_be_visible()
        assert not errors, errors
        context.close()
        print(width, "监控筛选栏滚动通过")
        return
    page.goto(ORIGIN)
    usage = page.get_by_role("region", name="用量与费用")
    expect(usage).to_be_visible()
    expect(usage.get_by_text("今日费用", exact=True)).to_be_visible()
    expect(usage.get_by_text("¥3.2242058", exact=True)).to_be_visible()
    expect(usage.get_by_text("用量 12,345 Token · 音频 1 小时 1 秒")).to_be_visible()
    expect(usage.get_by_text("本月费用", exact=True)).to_be_visible()
    expect(usage.get_by_text("¥21.17525165", exact=True)).to_be_visible()
    expect(usage.get_by_text("按北京时间的结算日期统计", exact=False)).to_be_visible()
    expect(usage.get_by_role("link", name="查看明细")).to_have_attribute(
        "href", "/settings/billing"
    )
    task_feed = page.get_by_role("region", name="任务动态")
    expect(task_feed).to_be_visible()
    expect(task_feed.get_by_text("6 项进行中", exact=True)).to_be_visible()
    expect(task_feed.get_by_text("盘后复盘", exact=True)).to_be_visible()
    expect(
        task_feed.get_by_text("显示前 3 项，另有 3 项可在任务中心查看。")
    ).to_be_visible()
    expect(
        task_feed.get_by_role("progressbar", name="实时主题时间轴进度")
    ).to_have_attribute("aria-valuenow", "42")
    expect(task_feed.get_by_role("link", name="6 项进行中")).to_have_attribute(
        "href", "/tasks?from=overview&state=active"
    )
    feed = page.get_by_role("region", name="近期直播")
    expect(feed).to_be_visible()
    live = page.get_by_role("region", name="正在直播")
    if empty:
        expect(feed.get_by_text("暂无直播记录")).to_be_visible()
        expect(live).to_have_count(0)
    else:
        active_row = live.get_by_role("link", name="海风说财经", exact=False)
        expect(active_row).to_have_attribute("href", "/live/" + key(1))
        expect(active_row).to_contain_text("直播中 · 录制中")
        expect(active_row).to_contain_text("#" + key(1)[:8])
        fallback = live.get_by_role("link", name="候场平台昵称", exact=False)
        expect(fallback).to_have_attribute("href", "/live?monitor=" + key(102))
        expect(fallback).to_contain_text("暂无场次")
        history_row = feed.get_by_role("link", name="市场研判", exact=False)
        expect(history_row).to_have_attribute("href", "/live/" + key(5))
        expect(history_row).to_contain_text("#" + key(5)[:8])
        expect(history_row).to_contain_text("市场研判账号")
        expect(history_row).to_contain_text("已结束 · 录制失败")
        expect(history_row).not_to_contain_text("AI 处理失败")
        expect(history_row).to_contain_text("2026/12/18 07:00:00")
        expect(history_row).to_contain_text("01:00:00")
        expect(live.get_by_text("直播场次 / 平台", exact=True)).to_have_count(1)
        expect(feed.get_by_text("直播场次 / 平台", exact=True)).to_have_count(1)
        row_class = history_row.get_attribute("class")
        grid_class = history_row.locator(":scope > div").get_attribute("class")
        assert (
            active_row.get_attribute("class")
            == row_class
            == fallback.get_attribute("class")
        )
        assert active_row.locator(":scope > div").get_attribute("class") == grid_class
        assert fallback.locator(":scope > div").get_attribute("class") == grid_class
        # 平台标识只作辅助身份信息，两处均与名称字号相称。
        for region in (live, feed):
            for logo in region.get_by_role("img").all():
                expect(logo.locator("svg")).to_have_css("width", "16px")
                expect(logo.locator("svg")).to_have_css("height", "16px")
        expect(
            feed.get_by_role("heading", name="2026/12/18", exact=True)
        ).to_be_visible()
        expect(page.get_by_text("未开播账号")).to_have_count(0)
        expect(feed.get_by_text("海风说财经")).to_have_count(0)
    for name in ["今日简报", "每日播报", "智能推荐", "关键指标"]:
        expect(page.get_by_role("region", name=name)).to_have_count(0)
    page.screenshot(
        path=bundle.parent / f"overview-{width}-{'empty' if empty else 'live'}.png"
    )
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert page.locator("main").evaluate("n => n.scrollWidth <= n.clientWidth")
    expect(page.get_by_test_id("overview-page").get_by_role("searchbox")).to_have_count(
        0
    )
    if not empty:
        page.get_by_role("button", name="B站", exact=True).click()
        expect(feed.get_by_text("价值投资研究", exact=True)).to_be_visible()
        expect(feed.get_by_text("市场研判")).to_have_count(0)
        expect(active_row).to_be_visible()
        expect(fallback).to_be_visible()
        more = feed.get_by_role("link", name="查看更多", exact=True)
        expect(more).to_have_attribute("href", "/live?from=overview&platform=bilibili")
        more.click()
        narrowed = page.get_by_role("region", name="总览直播记录")
        expect(
            narrowed.get_by_role("link").filter(has_text="价值投资研究")
        ).to_be_visible()
        expect(narrowed.get_by_role("link").filter(has_text="市场研判")).to_have_count(
            0
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        source = page.get_by_role("region", name="来自总览的直播范围")
        expect(source.get_by_role("link", name="返回总览")).to_have_attribute(
            "href", "/"
        )
        search = page.get_by_label("搜索直播记录", exact=True)
        search.fill("价值投资")
        page.wait_for_url("**/live?from=overview&platform=bilibili&refined=1")
        assert "价值投资" not in unquote(urlsplit(page.url).query)
        source.get_by_role("link", name="全部直播", exact=True).click()
        records = page.get_by_role("region", name="全部直播记录")
        row = records.get_by_role("link", name="市场研判", exact=False)
        expect(row).to_be_visible()
        assert row.get_attribute("class") == row_class
        assert row.locator(":scope > div").get_attribute("class") == grid_class
        monitors_region = page.get_by_role("region", name="直播监控")
        filters = monitors_region.get_by_role("group", name="筛选监控账号")
        expect(filters.get_by_role("button")).to_have_text(
            ["全部", "直播中", "未开播", "状态未知"]
        )
        filters.get_by_role("button", name="未开播", exact=True).click()
        expect(monitors_region.get_by_text("未开播账号", exact=True)).to_be_visible()
        expect(monitors_region.get_by_text("海风说财经账号", exact=True)).to_have_count(
            0
        )
        search.fill("市场研判")
        page.wait_for_url("**/live?from=overview&refined=1")
        assert "市场研判" not in unquote(urlsplit(page.url).query)
        page.go_back()
        expect(narrowed).to_be_visible()
        expect(search).to_have_value("价值投资")
        page.go_forward()
        expect(records).to_be_visible()
        expect(search).to_have_value("市场研判")
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert "25" in list_limits
    assert ("100" in list_limits) == (not empty), list_limits
    assert not errors, errors
    context.close()
    print(width, "空状态" if empty else "直播、近期直播和筛选隔离通过")


if __name__ == "__main__":
    require_local_browser()
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width in (390, 1440):
                verify(browser, bundle, width, 720, False, monitor_scroll=True)
            if "--monitor-scroll" not in sys.argv:
                for width, height in [(320, 640), (390, 844), (768, 900), (1440, 900)]:
                    for empty in (False, True):
                        verify(browser, bundle, width, height, empty)
        finally:
            browser.close()
