"""合成数据下核对直播、博主筛选和直播工作区页签的实际样式。"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Locator, Route, expect, sync_playwright
from test_web_optimizations import fixture_state


def selected_style(group: Locator) -> dict[str, str]:
    selected = group.get_by_role("button", pressed=True)
    expect(selected).to_have_count(1)
    selected.evaluate(
        "button => Promise.all(button.getAnimations().map(a=>a.finished))"
    )
    return selected.evaluate("""button => {
      const style = getComputedStyle(button);
      const group = button.parentElement;
      const probe = document.createElement("span");
      probe.style.transition = "none";
      probe.style.color = "var(--fi-accent)";
      group.append(probe);
      const accent = getComputedStyle(probe).color;
      const tint = button.matches(".reading-tabs button:hover") ? 10 : 7;
      probe.style.backgroundColor = `color-mix(in oklab, var(--fi-accent) ${tint}%, transparent)`;
      const readingBackground = getComputedStyle(probe).backgroundColor;
      probe.remove();
      if (style.color !== accent || group.scrollWidth > group.clientWidth + 1)
        throw new Error(JSON.stringify([innerWidth,group.ariaLabel,style.color,accent,group.scrollWidth,group.clientWidth]));
      const line = getComputedStyle(button, "::after");
      return {readingBackground, color:style.color, background:style.backgroundColor, shadow:style.boxShadow,
        line:line.borderBottomWidth, lineColor:line.borderBottomColor, bottom:line.bottom,
        height:style.height, radius:style.borderRadius, padding:style.padding, font:style.font,
        surface:getComputedStyle(group).backgroundColor};
    }""")


def verify(bundle: Path) -> None:
    require_local_browser()
    data = fixture_state()
    fixtures = data["fixtures"]
    session = {**data["detail"], "title": "跨市场收盘回顾与明日交易日程" * 8}
    path = "/live/" + session["id"]
    detail = "/api/v1/live-sessions/" + session["id"]
    content = "/api/v1/contents/" + session["content_id"]
    empty = {"items": [], "next_cursor": None, "total_count": 0}
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {**empty, "accounts": []},
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/live-sessions": empty,
        detail: session,
        detail + "/playback": {"session_id": session["id"], "items": []},
        content + "/transcript": {"items": [], "next_cursor": None},
        **CONFIG_STATUS_API,
    }
    errors = []

    def intercept(route: Route) -> None:
        url = urlsplit(route.request.url)
        asset = (bundle / url.path.lstrip("/")).resolve()
        if url.netloc != "controls.invalid" or route.request.method != "GET":
            route.abort()
        elif url.path in ("/live", "/creators", path):
            route.fulfill(path=bundle / "index.html")
        elif url.path.startswith("/assets/") and asset.is_relative_to(bundle):
            route.fulfill(path=asset)
        elif url.path in api:
            route.fulfill(json=api[url.path])
        elif url.path in (
            "/api/v1/stream",
            content + "/timeline",
            content + "/live-summary",
            "/favicon.ico",
            "/favicon.svg",
        ):
            route.fulfill(status=204)
        else:
            errors.append(url.path)
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for theme in ("light", "dark"):
                page = browser.new_page(
                    color_scheme=theme, reduced_motion="reduce", service_workers="block"
                )
                page.route("**/*", intercept)
                page.on("pageerror", lambda error: errors.append(str(error)))
                for width in (1440, 320):
                    page.set_viewport_size({"width": width, "height": 800})
                    styles = []
                    for route, group, name in (
                        ("/live", "筛选监控账号", "未开播"),
                        ("/creators", "筛选博主", "已启用"),
                        (path, "切换工作区", "时间轴"),
                    ):
                        page.goto("https://controls.invalid" + route)
                        controls = page.get_by_role("group", name=group)
                        button = controls.get_by_role("button", name=name, exact=True)
                        if route == path:
                            controls.get_by_role("button", name="逐字稿").press("Home")
                            first = controls.get_by_role("button").first
                            expect(first).to_be_focused()
                            if first.inner_text() == "总结":
                                first.press("ArrowRight")
                            expect(button).to_be_focused()
                        else:
                            button.click()
                        expect(button).to_have_attribute("aria-pressed", "true")
                        styles.append(selected_style(controls))
                        assert page.evaluate(
                            "document.documentElement.scrollWidth <= innerWidth"
                        )
                    expand = page.get_by_role("button", name="展开完整标题")
                    expect(expand).to_be_visible()
                    title = page.locator(".detail-header h1")
                    assert title.evaluate("el => el.scrollWidth > el.clientWidth")
                    expand.press("Enter")
                    collapse = page.get_by_role("button", name="收起标题")
                    expect(collapse).to_be_focused()
                    assert title.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                    collapse.press("Space")
                    expect(expand).to_be_focused()
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth"
                    )
                    live, creators, tabs = styles
                    assert live == creators, styles
                    assert (
                        live["surface"] != live["background"]
                        and live["shadow"] != "none"
                    )
                    assert tabs["color"] == live["color"] and tabs["shadow"] == "none"
                    assert (
                        tabs["background"]
                        == tabs["readingBackground"]
                        != "rgba(0, 0, 0, 0)"
                    )
                    assert tabs["line"] == "2px" and tabs["lineColor"] == tabs["color"]
                    assert tabs["bottom"] == "0px" and live["line"] == "0px"
                    assert not errors, errors
                    print(
                        theme, width, live["color"], "筛选样式、内容页签与键盘焦点通过"
                    )
                page.close()
            touch = browser.new_page(
                viewport={"width": 320, "height": 640},
                is_mobile=True,
                has_touch=True,
                service_workers="block",
            )
            touch.route("**/*", intercept)
            touch.on("pageerror", lambda error: errors.append(str(error)))
            touch.goto("https://controls.invalid/creators")
            field = touch.get_by_label("搜索博主", exact=True)
            field.fill("沪深")
            clear = touch.get_by_role("button", name="清空搜索", exact=True)
            for target in (field, clear):
                box = target.bounding_box()
                assert box and min(box["width"], box["height"]) >= 44, box
            clear.tap()
            expect(field).to_be_focused()
            bar = touch.locator(".list-toolbar")
            expect(bar).to_have_css("position", "sticky")
            bar.evaluate("el => el.style.minHeight='240px'")
            expect(bar).to_have_css("position", "static")
            touch.set_viewport_size({"width": 390, "height": 844})
            expect(bar).to_have_css("position", "sticky")
            assert not errors, errors
            touch.close()
            print("触屏搜索、过高工具栏释放及尺寸恢复通过")
        finally:
            browser.close()


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve())
