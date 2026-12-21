"""首页沙箱浏览器验收，全部业务响应使用本地合成数据。"""

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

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
    browser: Browser, bundle: Path, width: int, height: int, empty: bool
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
            "account_id": key(i + 60),
            "creator_id": row["creator_id"],
            "name": row["creator_name"],
            "platform_nickname": row["platform_nickname"],
            "platform": row["platform"],
            "state": "LIVE",
            "reason": None,
        }
        for i, row in enumerate(active)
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
    api = {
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
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream":
            route.fulfill(status=204)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page.goto(ORIGIN)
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
        expect(fallback).to_have_attribute("href", "/live")
        expect(fallback).to_contain_text("暂无场次")
        history_row = feed.get_by_role("link", name="市场研判", exact=False)
        expect(history_row).to_have_attribute("href", "/live/" + key(5))
        expect(history_row).to_contain_text("#" + key(5)[:8])
        expect(history_row).to_contain_text("市场研判账号")
        expect(history_row).to_contain_text("已结束 · 录制失败")
        expect(history_row).to_contain_text("AI 处理失败")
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
    for name in ["今日简报", "每日播报", "智能推荐", "任务动态", "关键指标"]:
        expect(page.get_by_role("region", name=name)).to_have_count(0)
    page.screenshot(
        path=bundle.parent / f"overview-{width}-{'empty' if empty else 'live'}.png"
    )
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert page.locator("main").evaluate("n => n.scrollWidth <= n.clientWidth")
    if not empty:
        search = page.get_by_role("searchbox", name="搜索总览")
        search.fill("价值投资")
        expect(feed.get_by_text("价值投资研究", exact=True)).to_be_visible()
        expect(live).to_have_count(0)
        search.fill("抖音 录制失败 07:00")
        expect(history_row).to_be_visible()
        expect(feed.get_by_text("价值投资研究", exact=True)).to_have_count(0)
        page.get_by_role("button", name="清空搜索").click()
        page.get_by_role("button", name="B站", exact=True).click()
        expect(feed.get_by_text("价值投资研究", exact=True)).to_be_visible()
        expect(feed.get_by_text("市场研判")).to_have_count(0)
        expect(live.get_by_text("海风说财经")).to_have_count(0)
        feed.get_by_role("link", name="查看全部", exact=True).click()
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
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert not errors, errors
    context.close()
    print(width, "空状态" if empty else "直播、近期直播、搜索和筛选通过")


if __name__ == "__main__":
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [(320, 640), (390, 844), (768, 900), (1440, 900)]:
                for empty in (False, True):
                    verify(browser, bundle, width, height, empty)
        finally:
            browser.close()
