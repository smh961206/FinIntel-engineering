"""使用 pnpm build 生成的静态资源和合成接口响应验证词库管理页面。"""

import json
import os
import subprocess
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
published_id = "00000000-0000-4000-8000-000000000091"
published = {
    **initial,
    "id": published_id,
    "revision": 1,
    "state": "published",
    "created_at": "2026-12-21T00:00:00Z",
    "published_at": "2026-12-21T00:00:00Z",
}
published_info = {
    "id": published_id,
    "creator_id": None,
    "base_version_id": None,
    "revision": 1,
    "state": "published",
    "created_at": "2026-12-21T00:00:00Z",
    "published_at": "2026-12-21T00:00:00Z",
}
draft_id = "00000000-0000-4000-8000-000000000092"
draft = {
    **published,
    "id": draft_id,
    "base_version_id": published_id,
    "revision": 2,
    "state": "draft",
    "published_at": None,
    "terms": [
        *published["terms"],
        {"term": "草稿词条", "cues": [], "approved_aliases": []},
    ],
}
draft_info = {
    "id": draft_id,
    "creator_id": None,
    "base_version_id": published_id,
    "revision": 2,
    "state": "draft",
    "created_at": "2026-12-21T01:00:00Z",
    "published_at": None,
}


def check_scope(page) -> None:
    directory = page.get_by_role("complementary", name="词库目录")
    expect(directory).to_be_in_viewport()
    toggle = directory.get_by_role("button", name="词库目录")
    if toggle.is_visible():
        toggle.click()
    expect(directory.get_by_role("button", name="全局词库")).to_have_attribute(
        "aria-pressed", "true"
    )
    search = directory.get_by_role("textbox", name="搜索词库")
    search.fill("海风")
    row = directory.get_by_role("button", name=creator["name"])
    expect(row).to_be_in_viewport()
    assert directory.evaluate("el => el.scrollWidth <= el.clientWidth")
    row.click()
    expect(page.get_by_text("博主词条", exact=True)).to_be_visible()
    expect(
        page.get_by_role("tab", name="词库工程 · " + creator["name"], exact=True)
    ).to_have_attribute("aria-selected", "true")
    expect(page).to_have_url("https://glossary.invalid/glossary")
    if toggle.is_visible():
        toggle.click()
    expect(row).to_have_attribute("aria-pressed", "true")
    assert directory.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    search.fill("")
    if (
        toggle.is_visible()
        and not directory.get_by_role("button", name="全局词库").is_visible()
    ):
        toggle.click()
    directory.get_by_role("button", name="全局词库").click()
    expect(page.get_by_text("融资融券", exact=True)).to_be_visible()
    expect(page).to_have_url("https://glossary.invalid/glossary")


def check_directory_focus(page, width: int, height: int) -> None:
    directory = page.get_by_role("complementary", name="词库目录")
    field = directory.get_by_role("textbox", name="搜索词库")
    toggle = directory.get_by_role("button", name="词库目录")
    field.fill("海风")
    field.evaluate("el => el.setSelectionRange(0, 1, 'backward')")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(toggle).to_have_attribute("aria-expanded", "true")
    assert toggle.evaluate("el => el.offsetHeight >= 44")
    expect(field).to_be_focused()
    assert field.evaluate(
        "el => [el.selectionStart, el.selectionEnd, el.selectionDirection]"
    ) == [0, 1, "backward"]
    field.fill("")
    directory.get_by_role("button", name="全局词库").click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()
    page.set_viewport_size({"width": width, "height": height})
    expect(directory.get_by_role("button", name="全局词库")).to_be_focused()


def check_term_position(page, width: int, height: int) -> None:
    directory = page.get_by_role("complementary", name="词库目录")
    owner = directory.get_by_role("button", name=creator["name"])
    global_row = directory.get_by_role("button", name="全局词库")
    field = page.get_by_role("textbox", name="搜索词条")
    owner.click()
    expect(page.get_by_text("博主词条", exact=True)).to_be_visible()
    field.fill("分页词条")
    page.get_by_role("button", name="下一页", exact=True).click()
    edit = page.get_by_role("button", name="编辑 分页词条51", exact=True)
    expect(edit).to_be_visible()
    field.focus()
    field.evaluate("el => el.setSelectionRange(1, 3, 'backward')")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(edit).to_be_visible()
    page.set_viewport_size({"width": width, "height": height})
    global_row.click()
    expect(page.get_by_text("融资融券", exact=True)).to_be_visible()
    expect(field).to_have_value("")
    owner.click()
    expect(edit).to_be_visible()
    expect(owner).to_be_focused()
    for refresh in (False, True):
        if refresh:
            page.reload()
            expect(edit).to_be_visible()
        expect(field).to_have_value("分页词条")
        assert field.evaluate(
            "el => [el.selectionStart, el.selectionEnd, el.selectionDirection]"
        ) == [1, 3, "backward"]
    edit.click()
    expect(page.get_by_role("dialog", name="编辑词条")).to_be_visible()
    page.keyboard.press("Escape")
    expect(edit).to_be_focused()
    page.get_by_role("button", name="删除 分页词条51", exact=True).click()
    page.get_by_role("dialog", name="删除词条").get_by_role(
        "button", name="删除", exact=True
    ).click()
    previous = page.get_by_role("button", name="编辑 分页词条50", exact=True)
    expect(previous).to_be_focused()
    expect(previous).to_be_in_viewport()
    assert previous.evaluate("""button => {
      const r = button.getBoundingClientRect();
      return button.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    }""")
    global_row.click()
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


def check_directory_sticky(page) -> None:
    offset = page.locator('aside[aria-label="词库目录"]').evaluate("""el => {
      const workspace = document.querySelector('#app-workspace');
      const grid = el.parentElement;
      const before = workspace.scrollTop;
      const minHeight = grid.style.minHeight;
      grid.style.minHeight = '1600px';
      workspace.scrollTop = 360;
      const top = el.getBoundingClientRect().top - workspace.getBoundingClientRect().top;
      grid.style.minHeight = minHeight;
      workspace.scrollTop = before;
      return top;
    }""")
    assert abs(offset - 16) < 1, offset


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
        "/api/v1/glossary": published,
        "/api/v1/live-monitors": {"items": []},
        **CONFIG_STATUS_API,
    }
    newer_id = "00000000-0000-4000-8000-000000000093"
    drafts = {
        newer_id: {**draft_info, "id": newer_id, "revision": 3},
        draft_id: draft_info.copy(),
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
                    "terms": [
                        {"term": "博主词条", "cues": [], "approved_aliases": []},
                        *(
                            {
                                "term": f"分页词条{index}",
                                "cues": [],
                                "approved_aliases": [],
                            }
                            for index in range(1, 52)
                        ),
                    ],
                }
            )
        elif path == f"/api/v1/glossary/versions/{published_id}":
            route.fulfill(json=published)
        elif path == "/api/v1/glossary/versions":
            route.fulfill(json={"items": [*drafts.values(), published_info]})
        elif path.startswith("/api/v1/glossary/versions/"):
            resource = path.removeprefix("/api/v1/glossary/versions/")
            key, _, action = resource.partition("/")
            info = drafts[key]
            if action == "discard":
                assert route.request.method == "POST"
                assert info["state"] == "draft"
                info["state"] = "discarded"
                route.fulfill(json={"ok": True})
            else:
                assert not action
                assert route.request.method == "GET"
                route.fulfill(json={**draft, **info})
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
    expect(page.get_by_role("heading", name="词库工程", exact=True)).to_be_visible()
    expect(page.get_by_text("融资融券", exact=True)).to_be_visible()
    check_scope(page)
    if width >= 1024:
        check_directory_sticky(page)
        check_directory_focus(page, width, height)
        check_term_position(page, width, height)
    page.get_by_role("button", name="打开版本历史").click()
    history = page.get_by_role("dialog", name="版本历史")
    expect(history).to_be_visible()
    check_dialog_title(history, "版本历史")
    history.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
    sheet = history.bounding_box()
    assert sheet is not None
    assert abs(sheet["x"] + sheet["width"] - width) < 1, sheet
    assert abs(sheet["width"] - min(width - 16, 440)) < 1, sheet
    version = history.get_by_role("button", name="已发布 V1")
    expect(version).to_be_visible()
    expect(version).to_have_attribute("aria-pressed", "true")
    expect(history.get_by_role("list", name="版本历史")).to_be_visible()
    selected = history.get_by_role("button", name="草稿 V2")
    selected.click()
    draft_switch = page.get_by_role("button", name="打开版本历史，当前为草稿 V2")
    expect(draft_switch).to_be_visible()
    if width >= 1024:
        page.set_viewport_size({"width": 390, "height": 844})
        with page.expect_response(f"**/api/v1/glossary/versions/{draft_id}"):
            page.reload()
        expect(draft_switch).to_be_visible()
        expect(page.get_by_role("button", name="编辑 草稿词条")).to_be_visible()
        expect(page.get_by_role("button", name="发布词库")).to_be_enabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.set_viewport_size({"width": width, "height": height})
    draft_switch.click()
    for revision in (3, 2):
        expect(selected).to_have_attribute("aria-pressed", "true")
        history.get_by_role("button", name=f"丢弃 V{revision} 草稿").click()
        title = f"丢弃草稿 V{revision}？"
        confirm = page.get_by_role("dialog", name=title)
        expect(confirm).to_be_visible()
        check_dialog_title(confirm, title)
        message = "切回当前发布版" if revision == 2 else "保留当前查看的版本"
        expect(confirm).to_contain_text(message)
        confirm.get_by_role("button", name="确认丢弃").click()
        expect(confirm).to_have_count(0)
        expect(history.get_by_role("status")).to_have_text(f"已丢弃草稿 V{revision}")
        expect(history.get_by_role("button", name=f"草稿 V{revision}")).to_have_count(0)
        expect(selected if revision == 3 else version).to_be_focused()
    expect(version).to_have_attribute("aria-pressed", "true")
    history.get_by_role("button", name="已丢弃").click()
    discarded_row = history.get_by_text("已丢弃 V2")
    expect(discarded_row).to_be_visible()
    discarded_row.click()
    expect(history.get_by_text("草稿词条")).to_be_visible()
    history.get_by_role("button", name="可用版本").click()
    version.click()
    expect(history).to_have_count(0)
    expect(page.locator("section").get_by_text("未保存修改")).to_have_count(0)
    expect(page.get_by_text("当前编辑基线为已发布 V1。")).to_be_visible()
    expect(page.get_by_role("button", name="保存草稿")).to_be_disabled()
    expect(page.get_by_text("融资融券", exact=True)).to_be_visible()
    # 拉长词条列表，核对编辑栏换行后搜索栏仍紧贴其下沿。
    delta = page.locator(".list-toolbar").evaluate("""bar => {
      const ws = document.querySelector("#app-workspace");
      const editor = document.querySelector(".editor-toolbar");
      const table = document.querySelector('table[aria-label="词条列表"]');
      const start = ws.scrollTop;
      const height = table.style.height;
      table.style.height = "160vh";
      ws.scrollTop += bar.getBoundingClientRect().top - ws.getBoundingClientRect().top + 100;
      const gap = bar.getBoundingClientRect().top - editor.getBoundingClientRect().bottom;
      table.style.height = height;
      ws.scrollTop = start;
      return gap;
    }""")
    assert abs(delta) < 1, (width, delta)
    if width >= 1440:
        check_columns(page.locator("thead"))
    dims = page.evaluate("""() => [innerWidth,document.documentElement.scrollWidth]""")
    assert dims[1] <= dims[0], dims
    edit = page.get_by_role("button", name="编辑 融资融券")
    edit.scroll_into_view_if_needed()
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
    assert geometry["top"] >= 0, geometry
    assert geometry["bottom"] <= geometry["viewport"], geometry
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
    expect(page.get_by_role("button", name="新增词条")).to_be_focused()
    expect(page.get_by_role("button", name="保存草稿", exact=True)).to_be_enabled()
    page.set_viewport_size({"width": width, "height": height})
    expect(dialog).to_have_count(0)
    # 默认只显示已接入页面，在短视口核对结果滚动时搜索框保持定位。
    page.set_viewport_size({"width": width, "height": 520})
    page.keyboard.press("Control+k")
    search = page.get_by_label("全局搜索关键词")
    expect(search).to_be_visible()
    check_dialog_title(dialog, "全局搜索")
    dialog.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
    before = search.bounding_box()["y"]
    expect(dialog.get_by_text("上一页", exact=True)).to_have_count(0)
    expect(dialog.get_by_text("下一页", exact=True)).to_have_count(0)
    expect(dialog.get_by_text("系统设置", exact=True)).to_have_count(1)
    last_entry = (
        dialog.get_by_role("region", name="导航入口").get_by_role("button").last
    )
    last_entry.scroll_into_view_if_needed()
    expect(last_entry).to_be_in_viewport()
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
    print(f"{width}×{height}：词库切换、博主检索、编辑交互、版本历史及内部滚动通过")
    context.close()


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in [(1440, 900), (768, 1024), (390, 844), (320, 640)]:
                verify(browser, width, height)
        finally:
            browser.close()
