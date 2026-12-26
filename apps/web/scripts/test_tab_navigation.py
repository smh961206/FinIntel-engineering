"""应用标签插入、最近访问回退、刷新恢复和重新打开的离线浏览器验收。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://tabs.invalid"


def verify(browser: Browser, bundle: Path, width: int, height: int) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(8000)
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
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {"items": [], "accounts": [], "next_cursor": None},
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/live-sessions": {"items": [], "next_cursor": None},
        "/api/v1/tasks": {"items": [], "next_cursor": None},
        "/api/v1/prompts": {"items": [], "next_cursor": None},
        **CONFIG_STATUS_API,
    }

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "tabs.invalid" or route.request.method != "GET":
            errors.append("非预期请求")
            route.abort()
        elif path in {"/contents", "/intelligence"}:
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
    page.goto(ORIGIN + "/contents")
    expect(page.get_by_role("tab", name="内容中心", exact=True)).to_be_visible()

    def check_touch_targets(container) -> None:
        if width >= 768:
            return
        small = container.get_by_role(
            "button"
        ).evaluate_all("""buttons => buttons
          .filter(b => b.offsetWidth < 44 || b.offsetHeight < 44)
          .map(b => [b.getAttribute("aria-label") || b.innerText, b.offsetWidth, b.offsetHeight])""")
        assert not small, small

    if width < 768:
        trigger = page.get_by_role("button", name="打开导航")
        expect(trigger).to_be_visible()
        assert trigger.evaluate(
            "button => button.offsetWidth >= 44 && button.offsetHeight >= 44"
        )
        trigger.click()
        check_touch_targets(page.get_by_role("dialog", name="FinIntel 导航"))
    nav = page.get_by_role("navigation", name="主导航")
    manage = nav.get_by_role("button", name="管理常用入口")
    manage.click()
    editor = page.get_by_role("dialog", name="管理常用入口")
    editor.get_by_role("button", name="固定任务中心", exact=True).click()
    editor.get_by_role("button", name="固定直播中心", exact=True).click()
    editor.get_by_role("button", name="上移直播中心", exact=True).press("Enter")
    expect(editor.get_by_role("button", name="上移直播中心")).to_have_attribute(
        "aria-disabled", "true"
    )
    check_touch_targets(editor)
    assert editor.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)
    expect(nav.get_by_role("button", name="直播中心", exact=True)).to_have_count(1)
    expect(
        nav.get_by_role("list", name="常用").get_by_role("button").first
    ).to_have_accessible_name("直播中心")
    page.reload()
    if width < 768:
        page.get_by_role("button", name="打开导航").click()
    expect(
        nav.get_by_role("list", name="常用").get_by_role("button").first
    ).to_have_accessible_name("直播中心")
    manage.click()
    for key in ("直播中心", "任务中心"):
        editor.get_by_role("button", name="取消固定" + key).click()
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)
    if width < 768:
        page.keyboard.press("Escape")
    expect(page.get_by_role("tab", name="内容中心", exact=True)).to_be_visible()
    page.evaluate(
        """() => {
        const saved=JSON.parse(localStorage.getItem('finintel-layout-v1'));
        saved.state.tabs=[
          {path:'/', title:'总览'},
          {path:'/contents', title:'内容中心'},
          {path:'/knowledge', title:'知识库'},
          {path:'/research', title:'AI 研究助手'},
          {path:'/views', title:'观点追踪'},
          {path:'/reports', title:'报告中心'},
        ];
        saved.state.tabHistory=[];
        localStorage.setItem('finintel-layout-v1', JSON.stringify(saved));
    }"""
    )
    page.goto(ORIGIN + "/contents")
    tabs = page.get_by_role("tablist", name="应用标签页")

    def paths() -> list[str]:
        return tabs.get_by_role("tab").evaluate_all(
            "nodes => nodes.map(node => node.dataset.tabPath)"
        )

    expect(tabs.get_by_role("tab", name="内容中心", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    page.evaluate(
        """() => {
        history.pushState({}, '', '/intelligence');
        window.dispatchEvent(new PopStateEvent('popstate'));
    }"""
    )
    expect(page).to_have_url(ORIGIN + "/intelligence")
    expect(tabs.get_by_role("tab", name="情报中心", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    assert paths() == [
        "/",
        "/contents",
        "/intelligence",
        "/knowledge",
        "/research",
        "/views",
        "/reports",
    ]

    page.reload()
    tabs = page.get_by_role("tablist", name="应用标签页")
    expect(tabs.get_by_role("tab", name="情报中心", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    assert paths() == [
        "/",
        "/contents",
        "/intelligence",
        "/knowledge",
        "/research",
        "/views",
        "/reports",
    ]
    # 首次关闭前没有历史记录。右键总览仍显示禁用项，Esc 不改变当前标签。
    home = tabs.get_by_role("tab", name="总览", exact=True)
    menu = page.get_by_role("menu", name="标签页操作")
    reopen = menu.get_by_role("menuitem", name="重新打开关闭的标签", exact=True)
    home.click(button="right")
    expect(reopen).to_be_disabled()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(page).to_have_url(ORIGIN + "/intelligence")

    tabs.get_by_role("button", name="关闭 情报中心", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/contents")
    expect(tabs.get_by_role("tab", name="内容中心", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )

    tabs.get_by_role("tab", name="知识库", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/knowledge")
    tabs.get_by_role("tab", name="观点追踪", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/views")
    tabs.get_by_role("button", name="关闭 观点追踪", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/knowledge")

    tabs.get_by_role("button", name="关闭 内容中心", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/knowledge")
    tabs.get_by_role("button", name="关闭 知识库", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/reports")
    tabs.get_by_role("button", name="关闭 报告中心", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/research")
    tabs.get_by_role("button", name="关闭 AI 研究助手", exact=True).click()
    expect(page).to_have_url(ORIGIN + "/")
    expect(tabs.get_by_role("tab")).to_have_count(1)

    # 只派发页面键盘事件，检查没有接管浏览器的恢复快捷键，不触发原生恢复操作。
    assert home.evaluate("""tab => ["ctrlKey", "metaKey"].every(modifier =>
        tab.dispatchEvent(new KeyboardEvent("keydown", {
            bubbles: true, cancelable: true, key: "T", code: "KeyT",
            shiftKey: true, [modifier]: true,
        }))
    )""")
    assert paths() == ["/"]

    # 先从固定总览右键恢复最后关闭的研究助手，再用键盘恢复上一项报告中心。
    home.click(button="right")
    expect(reopen).to_be_enabled()
    expect(reopen).to_be_in_viewport(ratio=1)
    reopen.click()
    expect(page).to_have_url(ORIGIN + "/research")
    research = tabs.get_by_role("tab", name="AI 研究助手", exact=True)
    expect(research).to_have_attribute("aria-selected", "true")
    assert paths() == ["/", "/research"]
    research.press("Shift+F10")
    expect(menu).to_be_visible()
    page.keyboard.press("End")
    expect(reopen).to_be_focused()
    page.keyboard.press("Enter")
    expect(page).to_have_url(ORIGIN + "/reports")
    expect(tabs.get_by_role("tab", name="报告中心", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    assert sorted(paths()) == ["/", "/reports", "/research"]

    restore = page.get_by_role("button", name="重新打开关闭的标签", exact=True)
    if width < 768:
        assert restore.evaluate("b => b.offsetWidth >= 44 && b.offsetHeight >= 44")
    restore.click()
    expect(page).to_have_url(ORIGIN + "/knowledge")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    expect(tabs.get_by_role("tab", name="知识库", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )

    # 在新文档启动前放入测试副本，避免旧页面迟到的滚动保存覆盖它。
    page.add_init_script("""(() => {
        const saved = JSON.parse(localStorage.getItem("finintel-layout-v1"));
        saved.state.tabs = [{path: "/", title: "总览"}, {path: "/prompts", title: "提示词工程"}];
        saved.state.tabHistory = [];
        saved.state.viewStates["/prompts"] = {
            values: {"prompt-editor": JSON.stringify({
                templateId: "template", baseId: "base", body: "丢弃测试正文", reason: "", key: "test",
            })},
        };
        localStorage.setItem("finintel-layout-v1", JSON.stringify(saved));
    })()""")
    page.goto(ORIGIN + "/contents")
    expect(tabs.get_by_role("tab", name="内容中心", exact=True)).to_be_visible()
    expect(restore).to_have_count(0)
    prompts = tabs.get_by_role("tab", name="提示词工程", exact=True)
    prompts.click()
    expect(page).to_have_url(ORIGIN + "/prompts")
    close_prompts = tabs.get_by_role("button", name="关闭 提示词工程", exact=True)
    close_prompts.click()
    confirm = page.get_by_role("dialog", name="关闭包含未保存提示词的标签？")
    confirm.get_by_role("button", name="放弃并关闭", exact=True).click()
    expect(confirm).to_have_count(0)
    expect(prompts).to_have_count(0)
    expect(page).to_have_url(ORIGIN + "/contents")
    home.click(button="right")
    reopen.click()
    expect(page).to_have_url(ORIGIN + "/prompts")
    expect(prompts).to_have_attribute("aria-selected", "true")
    assert not page.evaluate(
        "() => localStorage.getItem('finintel-layout-v1').includes('丢弃测试正文')"
    )
    close_prompts.click()
    expect(prompts).to_have_count(0)
    expect(confirm).to_have_count(0)
    assert not errors, errors
    context.close()
    print(width, "新标签紧跟来源、刷新保留顺序与历史、关闭回退、连续恢复及放弃草稿通过")


if __name__ == "__main__":
    require_local_browser()
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [(320, 640), (390, 844), (1440, 900)]:
                verify(browser, bundle, width, height)
        finally:
            browser.close()
