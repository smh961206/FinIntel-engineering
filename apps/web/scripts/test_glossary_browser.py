"""使用 pnpm build 生成的静态资源和合成接口响应验证词库管理页面。"""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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
initial = {
    "id": None,
    "creator_id": None,
    "base_version_id": None,
    "revision": 0,
    "state": "seed",
    "created_at": None,
    "published_at": None,
    "terms": [
        {
            "term": "融资融券",
            "cues": ["融资", "融券", "两融"],
            "approved_aliases": ["融资容券", "融资融劵"],
        },
        {
            "term": "恒生科技指数",
            "cues": ["恒科", "恒指"],
            "approved_aliases": ["恒生科计指数"],
        },
        {
            "term": "费城半导体指数",
            "cues": ["费半", "半导体", "英伟达"],
            "approved_aliases": ["费成半导体指数"],
        },
    ],
}
creator = {
    "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    "name": "海风财经研究室与长期市场观察" * 3,
    "active": True,
    "live_platform": None,
    "created_at": "2026-12-21T00:00:00Z",
    "revision": 1,
}


def check_scope(page) -> None:
    scope = page.get_by_role("group", name="词库范围")
    dedicated = scope.get_by_role("button", name="博主专用")
    expect(scope).to_be_in_viewport()
    expect(scope.get_by_role("button", name="全局词库")).to_have_attribute(
        "aria-pressed", "true"
    )
    dedicated.click()
    dialog = page.get_by_role("dialog", name="选择博主")
    search = dialog.get_by_role("textbox", name="搜索博主")
    expect(search).to_be_focused()
    search.fill("海风")
    row = dialog.get_by_role("button", name=creator["name"])
    expect(row).to_be_in_viewport()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    row.click()
    expect(page.get_by_text("博主词条", exact=True)).to_be_visible()
    expect(dedicated).to_have_attribute("aria-pressed", "true")
    expect(dedicated).to_contain_text(creator["name"])
    assert scope.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    dedicated.click()
    expect(row).to_have_attribute("aria-current", "true")
    page.keyboard.press("Escape")
    expect(dedicated).to_be_focused()
    scope.get_by_role("button", name="全局词库").click()
    expect(page.get_by_text("融资融券", exact=True)).to_be_visible()


def check_dialog_title(dialog, name: str) -> None:
    expect(dialog).to_have_accessible_name(name)
    title = dialog.get_by_role("heading", name=name, exact=True)
    expect(title.locator("svg")).to_have_count(1)
    icon = title.locator(':scope > svg:first-child[aria-hidden="true"]')
    expect(icon).to_be_visible()
    expect(icon).to_have_css("width", "16px")
    expect(icon).to_have_css("height", "16px")
    assert title.evaluate("el => el.scrollWidth <= el.clientWidth")


def verify(browser, width: int, height: int) -> None:
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        is_mobile=width < 700,
        has_touch=width < 700,
        reduced_motion="reduce",
    )
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {
            "items": [],
            "accounts": [],
            "total_count": 0,
            "next_cursor": None,
        },
        f"/api/v1/creators/{creator['id']}": creator,
        "/api/v1/live-sessions": {"items": [], "total_count": 0, "next_cursor": None},
        "/api/v1/tasks": {"items": [], "total_count": 0, "next_cursor": None},
        "/api/v1/glossary": initial,
        "/api/v1/glossary/versions": {"items": []},
        "/api/v1/live-monitors": {"items": []},
        **CONFIG_STATUS_API,
    }
    errors = []

    def intercept(route):
        url = urlsplit(route.request.url)
        path = url.path
        query = parse_qs(url.query)
        if url.netloc != "glossary.invalid":
            route.abort()
            return
        if path == "/glossary":
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path == "/api/v1/creators" and query.get("q", [""])[0] in ("", "海风"):
            route.fulfill(json={**api[path], "items": [creator], "total_count": 1})
        elif path == "/api/v1/glossary" and query.get("creator_id") == [creator["id"]]:
            route.fulfill(
                json={
                    **initial,
                    "creator_id": creator["id"],
                    "terms": [{"term": "博主词条", "cues": [], "approved_aliases": []}],
                }
            )
        elif path in api:
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream":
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
    page.goto("https://glossary.invalid/glossary")
    expect(page.get_by_role("heading", name="财经词库", exact=True)).to_be_visible()
    expect(page.get_by_text("融资融券", exact=True)).to_be_visible()
    check_scope(page)
    if width >= 1440:
        # 切回全局词库后，等待新表头应用实测的工具栏高度再检查滚动位置。
        toolbar_height = page.locator(".list-toolbar").evaluate("el => el.offsetHeight")
        expect(page.locator("thead")).to_have_css("top", f"{toolbar_height}px")
        check_columns(page.locator("thead"))
    dims = page.evaluate("""() => [innerWidth,document.documentElement.scrollWidth]""")
    assert dims[1] <= dims[0], dims
    edit = page.get_by_role("button", name="编辑 融资融券")
    expect(edit).to_be_in_viewport()
    page.get_by_role("button", name="新增词条").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    check_dialog_title(dialog, "新增词条")
    body = dialog.locator('[data-dialog-section="body"]')
    assert dialog.evaluate(
        "el => el.offsetHeight < parseFloat(getComputedStyle(el).maxHeight)"
    )
    assert dialog.evaluate("el => el.offsetWidth") == min(width - 24, 480)
    header = dialog.locator('[data-dialog-section="header"]')
    expect(header).to_have_css("border-bottom-color", "rgba(0, 0, 0, 0)")
    assert body.evaluate("el => el.scrollHeight === el.clientHeight")
    natural_height = dialog.evaluate("el => el.offsetHeight")
    assert body.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    # 缩短视口，验证长表单滚动时标题、操作区与整个弹窗位置保持不变。
    page.set_viewport_size({"width": width, "height": 360})
    page.wait_for_function("""() => {
      const box = document.querySelector('[role="dialog"]').getBoundingClientRect();
      const cap = innerWidth < 640 ? innerHeight - 24 : innerHeight * 0.85;
      return Math.abs(box.height - cap) < 1;
    }""")
    expect(header).not_to_have_css("border-bottom-color", "rgba(0, 0, 0, 0)")
    geometry = dialog.evaluate("""dialog => {
      const header = dialog.querySelector('[data-dialog-section="header"]');
      const body = dialog.querySelector('[data-dialog-section="body"]');
      const footer = dialog.querySelector('[data-dialog-section="footer"]');
      const before = [header.getBoundingClientRect().top, footer.getBoundingClientRect().bottom];
      body.scrollTop = body.scrollHeight;
      const after = [header.getBoundingClientRect().top, footer.getBoundingClientRect().bottom];
      const box = dialog.getBoundingClientRect();
      return {before, after, scrollTop: body.scrollTop, top: box.top, bottom: box.bottom,
              viewport: innerHeight, overflow: getComputedStyle(dialog).overflowY};
    }""")
    assert geometry["scrollTop"] > 0, geometry
    assert geometry["before"] == geometry["after"], geometry
    assert geometry["top"] >= 0 and geometry["bottom"] <= geometry["viewport"], geometry
    assert geometry["overflow"] == "hidden", geometry
    first = dialog.get_by_role("textbox", name="标准词")
    first.evaluate("""el => {
      el.setCustomValidity("校验测试");
      el.form.checkValidity();
      el.setCustomValidity("");
    }""")
    expect(first).to_be_in_viewport()
    page.set_viewport_size({"width": width, "height": height})
    expect(header).to_have_css("border-bottom-color", "rgba(0, 0, 0, 0)")
    assert dialog.evaluate("el => el.offsetHeight") == natural_height
    assert body.evaluate(
        "el => el.scrollTop === 0 && el.scrollHeight === el.clientHeight"
    )
    first.fill("测试词")
    dialog.get_by_role("textbox", name="关联词、简称").fill("关联")
    dialog.get_by_role("textbox", name="核准错词").fill("测式词")

    dialog.get_by_role("button", name="确认", exact=True).click()
    expect(page.get_by_text("测试词", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="保存草稿")).to_be_enabled()
    page.set_viewport_size({"width": width, "height": height})
    expect(dialog).to_have_count(0)
    page.keyboard.press("Control+k")
    search = page.get_by_label("全局搜索关键词")
    expect(search).to_be_visible()
    check_dialog_title(dialog, "全局搜索")
    dialog.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
    before = search.bounding_box()["y"]
    expect(dialog.get_by_text("上一页", exact=True)).to_have_count(0)
    expect(dialog.get_by_text("下一页", exact=True)).to_have_count(0)
    settings = dialog.get_by_text("系统设置", exact=True)
    settings.scroll_into_view_if_needed()
    expect(settings).to_be_in_viewport()
    assert body.evaluate("el => el.scrollTop > 0")
    assert abs(search.bounding_box()["y"] - before) < 1
    initial_height = dialog.evaluate("el => el.offsetHeight")
    search.fill("不会匹配导航的关键词")
    expect(dialog.get_by_text("没有匹配的页面、博主、直播场次或任务。")).to_be_visible()
    expect(dialog.get_by_text("导航入口", exact=True)).to_have_count(0)
    assert dialog.evaluate("el => el.offsetHeight") < initial_height
    assert body.evaluate("el => el.scrollTop === 0")
    assert abs(search.bounding_box()["y"] - before) < 1
    assert not errors, errors
    print(f"{width}×{height}：词库切换、博主检索、编辑交互、自适应弹窗及内部滚动通过")
    context.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in [(1440, 900), (768, 1024), (390, 844), (320, 640)]:
                verify(browser, width, height)
        finally:
            browser.close()
