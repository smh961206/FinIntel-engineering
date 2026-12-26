"""拦截脚本和接口，逐段检查启动、路由、数据加载和慢刷新。"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Route, expect, sync_playwright
from test_web_optimizations import fixture_state


def verify(
    browser: Browser, bundle: Path, width: int, theme: str, reduced: bool
) -> None:
    state = fixture_state()
    fixtures = state["fixtures"]
    page = browser.new_page(
        viewport={"width": width, "height": 800},
        color_scheme=theme,
        reduced_motion="reduce" if reduced else "no-preference",
        service_workers="block",
    )
    api = {
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/live-sessions": {"items": [], "next_cursor": None, "total_count": 0},
        **CONFIG_STATUS_API,
    }
    held: dict[str, Route] = {}
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def intercept(route: Route) -> None:
        url = urlsplit(route.request.url)
        path = url.path
        asset = (bundle / path.lstrip("/")).resolve()
        if url.netloc != "loading.invalid" or route.request.method != "GET":
            errors.append(path)
            route.abort()
        elif path == "/live":
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and asset.is_relative_to(bundle):
            if asset.suffix == ".js" and asset.name.startswith(("index-", "LivePage-")):
                held[asset.name.split("-")[0]] = route
            else:
                route.fulfill(path=asset)
        elif path in ("/api/v1/session", "/api/v1/live-monitors"):
            held[path.split("/")[-1]] = route
        elif path in api:
            route.fulfill(json=api[path])
        elif path in (
            "/api/v1/stream",
            "/favicon.ico",
            "/favicon.svg",
        ) or path.endswith("/avatar"):
            route.fulfill(status=204)
        else:
            errors.append(path)
            route.abort()

    def release_script(name: str) -> None:
        route = held.pop(name)
        route.fulfill(path=bundle / urlsplit(route.request.url).path.lstrip("/"))

    def capture(stage: str) -> None:
        assert page.evaluate("""() => [...document.querySelectorAll(
          'html, #app-workspace, [role=status]')].every(el => el.scrollWidth <= el.clientWidth + 1)
        """), stage
        if len(sys.argv) > 2:
            page.screenshot(path=Path(sys.argv[2]) / f"{stage}-{width}.png")

    page.route("**/*", intercept)
    page.goto("https://loading.invalid/live", wait_until="commit")
    boot = page.locator(".fi-boot")
    expect(boot).to_contain_text("正在启动工作台")
    expect(boot).to_have_css("display", "flex")
    expect(page.locator("#root")).to_have_css("opacity", "1")
    mark = boot.locator("strong")
    start = mark.bounding_box()
    color = boot.evaluate("el => getComputedStyle(el).backgroundColor")
    release_script("index")
    expect(boot).to_contain_text("正在连接本地 FinIntel 服务")
    assert mark.bounding_box() == start
    assert boot.evaluate("el => getComputedStyle(el).backgroundColor") == color
    assert page.locator("#root").evaluate("el => getComputedStyle(el).opacity") == "1"
    progress = boot.locator(".fi-track").evaluate(
        "el => getComputedStyle(el, '::after').animationName"
    )
    assert progress == ("none" if reduced else "fi-progress")
    capture("boot")
    held.pop("session").fulfill(json=fixtures["sessionFixture"])
    loading = page.locator(".fi-page-loading")
    expect(loading).to_have_css("animation-delay", "0s" if reduced else "0.12s")
    if not reduced:
        expect(loading).to_have_css("animation-duration", "0.15s")
    expect(loading).to_have_css("opacity", "1")
    expect(loading).to_contain_text("正在加载页面")
    expect(page.locator('[role="tablist"]')).to_be_visible()
    effect = loading.locator(".fi-skeleton").first.evaluate(
        "el => getComputedStyle(el, '::after').animationName"
    )
    assert effect == ("none" if reduced else "fi-sweep"), effect
    expect(loading.locator("svg")).to_have_css(
        "animation-name", "none" if reduced else "spin"
    )
    capture("page")
    release_script("LivePage")
    expect(loading).to_have_count(0)
    expect(page.get_by_role("status", name="正在读取直播监控")).to_be_visible()
    capture("list")
    response = {"items": state["monitors"]}
    held.pop("live-monitors").fulfill(json=response)
    panel = page.get_by_role("region", name="直播监控")
    row = panel.get_by_text(state["monitors"][0]["platform_nickname"], exact=True)
    expect(row).to_be_visible()
    if width == 1440:
        before = row.bounding_box()
        refresh = panel.locator(".fi-refresh")
        refresh.wait_for(state="attached", timeout=15000)
        expect(refresh).to_have_css("animation-delay", "0.6s")
        expect(refresh).to_have_css("opacity", "1")
        assert row.bounding_box() == before
        held.pop("live-monitors").fulfill(json=response)
        expect(refresh).to_have_count(0)
    assert not errors, errors
    page.close()
    print(width, theme, reduced, "启动、页面加载和数据占位通过")


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for size, mode, reduce in [
                (320, "dark", True),
                (390, "light", False),
                (1440, "light", False),
            ]:
                verify(chrome, Path(sys.argv[1]).resolve(), size, mode, reduce)
        finally:
            chrome.close()
