"""任务、博主和授权读取提示的跨页面沙箱验收。"""

import json
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://feedback.invalid"


def verify(browser: Browser, bundle: Path, width: int, height: int) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    context.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
        value: {writeText: () => Promise.reject(new Error('denied'))}
    })""")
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
    task = fixtures["taskFixture"]
    paused = {
        **task,
        "id": "paused-task",
        "kind": "ai.fake",
        "state": "RUNNING",
        "control": "paused",
    }
    cancelled = {
        **task,
        "id": "cancelled-task",
        "kind": "douyin.live",
        "state": "CANCELLED",
        "control": "cancel_requested",
    }
    task_path = "/tasks/" + task["id"]
    attempts_path = "/api/v1" + task_path + "/attempts"
    trace_path = "/api/v1" + task_path + "/trace"
    creator = {
        "id": "00000000-0000-4000-8000-000000000021",
        "name": "状态样式测试博主",
        "active": True,
        "live_platform": None,
        "created_at": "2026-12-15T00:00:00Z",
        "revision": 0,
        "delete_blocker": None,
    }
    creator_path = "/creators/" + creator["id"]
    session = {
        "id": "00000000-0000-4000-8000-000000000022",
        "content_id": "00000000-0000-4000-8000-000000000023",
        "creator_id": creator["id"],
        "platform": "bilibili",
        "platform_state": "OFFLINE",
        "session_state": "CLOSED",
        "recording_state": "STOPPED",
        "recording_stop_reason": "STREAM_ENDED",
        "ai_state": "UNKNOWN",
        "started_at": None,
        "ended_at": "2026-12-15T01:00:00Z",
        "recorded_ms": 50000,
        "lag_ms": None,
        "revision": 1,
        "detected_at": "2026-12-15T00:00:00Z",
    }
    live_path = "/live/" + session["id"]
    content_path = "/api/v1/contents/" + session["content_id"]
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {"items": [], "accounts": [], "next_cursor": None},
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/live-sessions": {"items": [], "next_cursor": None},
        "/api/v1/tasks": {"items": [task, paused, cancelled], "next_cursor": None},
        "/api/v1" + task_path: task,
        attempts_path: {"items": [], "next_cursor": None},
        "/api/v1" + creator_path: creator,
        "/api/v1" + creator_path + "/accounts": {"items": [], "next_cursor": None},
        "/api/v1/live-sessions/" + session["id"]: session,
        "/api/v1/live-sessions/" + session["id"] + "/playback": {
            "session_id": session["id"],
            "items": [],
        },
        content_path + "/transcript": {"items": [], "next_cursor": None},
        **CONFIG_STATUS_API,
    }
    # 每个资源首次读取失败，用户点击重试后返回真实结构的空列表或 fixture。
    failures = {attempts_path, "/api/v1/creators", "/api/v1/fake/credentials"}

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "feedback.invalid" or route.request.method != "GET":
            errors.append("非预期请求")
            route.abort()
        elif path in {"/creators", "/tasks", task_path, creator_path, live_path}:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path in failures:
            route.fulfill(
                status=409,
                json={
                    "title": "测试读取失败",
                    "status": 409,
                    "code": "CONFLICT",
                    "type": "about:blank",
                    "request_id": "fixture",
                    "retryable": False,
                },
            )
        elif path in api:
            route.fulfill(json=api[path])
        elif path == trace_path and parse_qs(parsed.query).get("section") in (
            ["timeline"],
            ["calls"],
            ["versions"],
            ["relations"],
        ):
            route.fulfill(json={"items": [], "next_cursor": None, "total_count": 0})
        elif path in {
            "/api/v1/stream",
            content_path + "/timeline",
            content_path + "/live-summary",
        }:
            route.fulfill(status=204)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page.goto(ORIGIN + "/tasks")
    row = page.locator('a[href="/tasks/paused-task"]')
    expect(row.get_by_text("运行中 · 已暂停", exact=True)).to_be_visible()
    expect(row.get_by_text("已暂停", exact=True)).to_have_count(0)
    # 样本时间固定，任务行按浏览器所在时刻的北京日期缩写。
    now = datetime.fromisoformat(page.evaluate("new Date().toISOString()"))
    today = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    days = (today - date(2026, 12, 14)).days
    if days == 0:
        expected = "08:00"
    elif days == 1:
        expected = "昨天 08:00"
    elif today.year == 2026:
        expected = "12/14 08:00"
    else:
        expected = "2026/12/14"
    expect(row.locator("time")).to_have_text(expected)
    expect(row.locator("time")).to_have_attribute("title", "2026/12/14 08:00:00")
    expect(page.get_by_text("控制状态", exact=True)).to_have_count(0)
    expect(page.get_by_text("取消中", exact=True)).to_have_count(0)
    if width >= 1200:
        updated = page.locator("[aria-hidden=true]").get_by_text("最近更新", exact=True)
        expect(updated).to_be_visible()
        header, value = updated.bounding_box(), row.locator("time").bounding_box()
        assert header and value and abs(header["x"] - value["x"]) < 2
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    page.goto(ORIGIN + task_path)
    detail = page.get_by_test_id("task-detail-page")
    detail_header = detail.locator("header")
    expect(detail.get_by_role("region", name="执行概况")).to_be_visible()
    expect(page.get_by_text("执行记录加载失败", exact=True)).to_have_count(0)

    def status_style(label: str) -> list:
        badge = page.locator("header").get_by_text(label, exact=True)
        expect(badge).to_be_visible()
        return badge.evaluate("""n => {
            const s=getComputedStyle(n), dot=n.querySelector('[aria-hidden="true"]');
            return [n.getBoundingClientRect().height,s.borderRadius,s.fontSize,s.fontWeight,
                s.paddingLeft,s.paddingTop,s.gap,dot.getBoundingClientRect().width,
                dot.getBoundingClientRect().height];
        }""")

    task_status_style = status_style("排队中")
    avatar = detail_header.locator(".lucide-list-checks").locator("..")
    expect(avatar).to_be_visible()
    size = 32 if width < 768 else 52
    expect(avatar).to_have_css("width", f"{size}px")
    expect(avatar).to_have_css("height", f"{size}px")
    assert (
        avatar.evaluate("n => parseFloat(getComputedStyle(n).borderRadius)") >= size / 2
    )
    expect(
        detail_header.get_by_text("#" + task["id"][:8], exact=True)
    ).to_have_attribute("title", task["id"])
    detail_header.get_by_role("button", name="复制任务 ID").click()
    expect(page.get_by_label("待复制内容")).to_have_value(task["id"])
    copy = page.get_by_role("dialog", name="手动复制")
    copy.get_by_role("button", name="关闭", exact=True).click()
    expect(copy).to_have_count(0)
    expect(page.get_by_text("最近更新", exact=True)).to_be_visible()
    expect(page.get_by_text("可调度时间", exact=True)).to_be_visible()
    expect(page.get_by_text("北京时间", exact=False)).to_have_count(0)
    detail_header.get_by_role("button", name="更多详情").click()
    drawer = page.get_by_role("dialog", name="更多详情")
    history = drawer.get_by_role("region", name="执行记录")
    failure = history.get_by_text("执行记录加载失败", exact=True)
    expect(failure).to_be_visible()
    expect(drawer.get_by_text("暂无可用的执行步骤记录。", exact=True)).to_be_visible()
    # 排队中任务没有执行记录，空区域高度可为零。确认真实重试响应和错误恢复。
    failures.remove(attempts_path)
    with page.expect_response(
        lambda response: urlsplit(response.url).path == attempts_path
    ) as retried:
        history.get_by_role("button", name="重试执行记录").click()
    assert retried.value.status == 200
    expect(failure).to_have_count(0)
    expect(history).to_be_attached()
    expect(history.get_by_label("正在读取执行记录")).to_have_count(0)
    drawer.get_by_role("button", name="关闭", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.get_by_test_id("platform-auth-trigger").click()
    auth = page.get_by_role("dialog", name="平台授权")
    expect(auth.get_by_text("平台授权状态读取失败。")).to_be_visible()
    failures.remove("/api/v1/fake/credentials")
    auth.get_by_role("button", name="重试平台授权状态").click()
    expect(auth.get_by_text("平台授权状态读取失败。")).to_have_count(0)
    for platform in ("bilibili", "douyin"):
        expect(auth.get_by_test_id(f"platform-credential-{platform}")).to_be_visible()
    auth.get_by_role("button", name="关闭").click()
    expect(auth).to_have_count(0)
    page.goto(ORIGIN + "/creators")
    retry = page.get_by_role("button", name="重试博主档案")
    expect(retry).to_be_visible()
    failures.remove("/api/v1/creators")
    retry.click()
    expect(page.get_by_text("还没有博主档案")).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.goto(ORIGIN + creator_path)
    assert status_style("已启用") == task_status_style
    page.goto(ORIGIN + live_path)
    assert status_style("已结束") == task_status_style
    page.goto(ORIGIN + "/creators")
    expect(page.get_by_text("还没有博主档案")).to_be_visible()
    if width >= 1200:
        paths = [
            "/",
            "/live?monitor=all",
            "/intelligence",
            "/contents",
            "/research",
            "/knowledge",
            "/views",
            "/reports",
            "/prompts",
            "/settings",
            "/contents/duplicates",
            "/contents/00000000-0000-4000-8000-000000000901",
            "/events/00000000-0000-4000-8000-000000000902",
            "/tasks",
            "/creators",
        ]
        page.evaluate(
            """paths => {
            const saved=JSON.parse(localStorage.getItem('finintel-layout-v1'));
            // 混入未登记参数与非 UUID 旧路径。恢复时仍应留下全部 15 个可用标签。
            const old=["/live?view=history", "/contents/example", "/events/example"];
            saved.state.tabs=[...old, ...paths].map(path=>({path,title:path}));
            localStorage.setItem('finintel-layout-v1',JSON.stringify(saved));
        }""",
            paths,
        )
        page.reload()
        tabs = page.get_by_role("tablist", name="应用标签页")
        expect(tabs.get_by_role("tab")).to_have_count(len(paths))
        page.wait_for_function(
            """() => document.querySelector('[role="tablist"]').scrollLeft > 0"""
        )
        switcher = page.get_by_title("查看已打开的标签")
        expect(switcher).to_contain_text("+")
        assert tabs.evaluate("el => getComputedStyle(el).scrollbarWidth === 'none'")
        assert tabs.evaluate("""list => {
            const divider = list.parentElement.querySelector('[title="查看已打开的标签"]').previousElementSibling;
            return getComputedStyle(list).borderRightWidth === "1px"
                && divider.offsetWidth === 1 && divider.offsetHeight > 0;
        }"""), "滚动标签和右侧操作之间、搜索和切换菜单之间均应有固定分隔线"

        def check_tab_edges() -> None:
            page.wait_for_function("""() => {
                const list = document.querySelector('[role=tablist]');
                const left = list.firstElementChild.getBoundingClientRect().right;
                const right = list.getBoundingClientRect().right - 1;
                return [...list.children].slice(1).every(tab => {
                    const rect = tab.getBoundingClientRect();
                    return rect.right <= left + 1 || rect.left >= right - 1 ||
                        (rect.left >= left - 1 && rect.right <= right + 1);
                });
            }""")
            assert switcher.evaluate("""el => [...el.querySelectorAll("span")].every(
                span => span.offsetHeight <= 20 && span.scrollWidth <= span.clientWidth
            )"""), "标签菜单与两位数量应保持单行"

        check_tab_edges()
        tabs.hover()
        page.mouse.wheel(0, -3000)
        page.wait_for_function(
            "() => document.querySelector('[role=tablist]').scrollLeft === 0"
        )
        page.mouse.wheel(0, 40)
        page.wait_for_function(
            "() => document.querySelector('[role=tablist]').scrollLeft > 0"
        )
        check_tab_edges()
        assert tabs.evaluate("el => el.scrollLeft > 0")
        expect(tabs.get_by_role("tab", name="博主管理", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        assert tabs.evaluate("""el => {
            const before = el.scrollLeft;
            for (const options of [{ctrlKey:true}, {shiftKey:true}, {deltaX:100}]) {
                const event = new WheelEvent("wheel", {deltaY:30, cancelable:true, ...options});
                if (!el.dispatchEvent(event) || el.scrollLeft !== before) return false;
            }
            return true;
        }""")
        live = tabs.get_by_role("tab", name="直播中心", exact=True)
        menu = page.get_by_role("navigation", name="主导航").get_by_role(
            "button", name="直播中心", exact=True
        )
        for _ in range(2):
            tabs.evaluate("n=>n.scrollLeft=n.scrollWidth")
            assert tabs.evaluate("n=>n.scrollLeft") > 0
            menu.click()
            expect(live).to_have_attribute("aria-selected", "true")
            page.wait_for_function("""() => {
                const list=document.querySelector('[role="tablist"]');
                const home=list.firstElementChild.getBoundingClientRect();
                const active=list.querySelector('[aria-selected="true"]').closest('[data-sort-tab]').getBoundingClientRect();
                return active.left >= home.right-1 && active.right <= list.getBoundingClientRect().right+1;
            }""")
            assert (
                tabs.locator('[role="tab"]').evaluate_all(
                    "nodes=>nodes.map(node=>node.dataset.tabPath)"
                )
                == paths
            )
            assert page.url.endswith("/live?monitor=all")
        page.get_by_role("navigation", name="主导航").get_by_role(
            "button", name="系统设置", exact=True
        ).click()
        settings = tabs.get_by_role("tab", name="系统设置", exact=True)
        expect(settings).to_have_text("系统设置")
        expect(settings).to_have_attribute("aria-selected", "true")
        expect(settings).to_have_attribute("data-tab-path", "/settings/status")
        expect(page.get_by_role("heading", name="系统概况", exact=True)).to_be_visible()
        disk = page.get_by_role("term").filter(has_text="剩余空间").locator("..")
        expect(disk.get_by_text("324.0 GiB", exact=True)).to_be_visible()
        expect(disk.get_by_text("总容量 1.0 TiB", exact=True)).to_be_visible()
        expect(tabs.get_by_role("tab")).to_have_count(len(paths))
        assert settings.locator("span").evaluate("n=>n.scrollWidth<=n.clientWidth"), (
            "系统设置标题不应出现省略号"
        )
        page.set_viewport_size({"width": 990, "height": height})
        expect(switcher).to_contain_text(re.compile(r"\+\d{2}"))
        check_tab_edges()
        page.set_viewport_size({"width": width, "height": height})
        check_tab_edges()
        settings.click(button="right")
        page.get_by_role("menuitem", name="固定标签", exact=True).click()
        expect(settings).to_have_attribute("data-pinned", "true")
        assert settings.locator("span").evaluate("n=>n.scrollWidth<=n.clientWidth"), (
            "固定图标不应挤掉系统设置标题"
        )
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert not errors, errors
    context.close()
    print(width, "任务、授权及博主提示和重试通过")


if __name__ == "__main__":
    require_local_browser()
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [(390, 844), (1440, 900)]:
                verify(browser, bundle, width, height)
        finally:
            browser.close()
