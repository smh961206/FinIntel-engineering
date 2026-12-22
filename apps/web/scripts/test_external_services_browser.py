"""使用独立构建和合成响应检查系统设置及外部服务管理的桌面/手机布局。"""

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Browser, Route, expect, sync_playwright
from sticky_checks import check_columns

WEB = Path(__file__).resolve().parents[1]
MODEL_ID = "00000000-0000-4000-8000-000000000091"


def verify(browser: Browser, width: int, height: int) -> None:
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
    initial = {
        "revision": 0,
        "published_at": None,
        "policy": {
            "paused": False,
            "disabled_provider_ids": [],
            "scope": "authorized",
            "scope_ids": [],
            "daily_limit": None,
            "monthly_limit": None,
        },
    }
    state = {
        "a_share_provider": "hithink",
        "catalog": [
            {
                "key": "deepseek.asr",
                "name": "DeepSeek ASR",
                "provider": "deepseek",
                "category": "ai",
                "capabilities": ["asr"],
                "model_ids": [],
                "endpoint": "https://api.deepseek.com/v1/tools/asr",
                "purpose": "直播与作品音频转写",
                "credential_fields": ["API Key"],
                "poc": "POC-04",
                "qualification": "",
                "registration_ids": [MODEL_ID],
                "registered_active": True,
                "source_selected": None,
            },
            *[
                {
                    "key": provider + ".financial",
                    "provider": provider,
                    "name": name,
                    "category": "financial",
                    "capabilities": ["financial"],
                    "model_ids": [],
                    "endpoint": "https://fixture.invalid",
                    "purpose": "A 股行情",
                    "credential_fields": [field],
                    "poc": "POC-07",
                    "qualification": "",
                    "registration_ids": [],
                    "registered_active": False,
                    "source_selected": provider == "hithink",
                }
                for provider, name, field in (
                    ("hithink", "同花顺 Financial-API", "API Key"),
                    ("tushare", "Tushare", "Pro Token"),
                )
            ],
            {
                "key": "longbridge.financial",
                "name": "Longbridge（长桥）",
                "provider": "longbridge",
                "category": "financial",
                "capabilities": ["financial"],
                "model_ids": [],
                "endpoint": "https://openapi.longbridge.com",
                "purpose": "港美股只读行情",
                "credential_fields": ["App Key", "App Secret", "Access Token"],
                "poc": "POC-07",
                "qualification": "",
                "registration_ids": [],
                "registered_active": False,
                "source_selected": None,
            },
        ],
        "providers": [
            {
                "id": MODEL_ID,
                "provider": "deepseek",
                "capability": "asr",
                "model_id": "deepseek-tools-asr",
                "endpoint": "https://api.deepseek.com/v1/tools/asr",
                "registered_active": True,
                "credential_managed": True,
                "pricing": {"rate_per_hour": "0.8", "price_version": "fixture"},
                "created_at": "2026-12-21T00:00:00Z",
            }
        ],
        "published": initial,
        "budget": {
            **fixtures["snapshotFixture"]["budget"],
            "revision": 1,
            "daily_limit": "2.00",
            "monthly_limit": "10.00",
        },
        "scenes": [
            {
                "code": "PT-025",
                "name": "实时财经逐字稿候选校对",
                "integration": "pilot",
                "vision": False,
                "defaults": {
                    "model": "flash",
                    "thinking": False,
                    "max_tokens": 2500,
                    "timeout_seconds": 45,
                    "upgrade_chars": 0,
                    "comparisons": {},
                },
            },
        ],
    }
    usage_row = {
        "reservation_id": MODEL_ID,
        "provider": "deepseek",
        "model_id": "deepseek-tools-asr",
        "task_id": "00000000-0000-4000-8000-000000000101",
        "task_kind": "live_segment.asr",
        "creator_name": "测试博主",
        "state": "settled",
        "estimated_amount": "0.01",
        "actual_amount": "0.008",
        "currency": "CNY",
        "created_at": "2026-12-21T00:00:00Z",
    }
    runtime_version = {
        "key": "deepseek.asr",
        "revision": 1,
        "published_at": "2026-12-21T00:00:00Z",
        "credential_configured": True,
        "values": {
            "endpoint": "https://api.deepseek.com/v1/tools/asr",
            "model_id": "deepseek-tools-asr",
            "price_version": "fixture",
            "rate_per_hour": "0.8",
            "preprocessing": "pcm16-v1",
            "input_per_million": None,
            "output_per_million": None,
        },
    }
    responses = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": {**fixtures["snapshotFixture"], "budget": state["budget"]},
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/external-services": state,
        "/api/v1/external-services/financial-credentials": [
            {"provider": name, "revision": 0, "published_at": None}
            for name in ("longbridge", "hithink", "tushare")
        ],
        "/api/v1/external-services/deepseek-credential": {
            "published_revision": 1,
            "loaded_revision": 1,
            "published_at": "2026-12-21T00:00:00Z",
            "credential_configured": True,
        },
        "/api/v1/external-services/runtime-config": [
            {
                "key": "deepseek.asr",
                "published": runtime_version,
                "loaded_revision": 1,
                "versions": [runtime_version],
            }
        ],
        "/api/v1/external-services/versions": {"items": [initial]},
    }
    bundle = Path(os.environ.get("FININTEL_UI_BUNDLE", WEB / "dist")).resolve()
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        is_mobile=width < 700,
        has_touch=width < 700,
    )
    errors: list[str] = []

    def intercept(route: Route) -> None:
        url = urlsplit(route.request.url)
        if url.netloc != "settings.invalid" or route.request.method != "GET":
            route.abort()
        elif url.path in ("/settings/appearance", "/settings/providers", "/settings/billing"):
            route.fulfill(path=bundle / "index.html")
        elif url.path.startswith("/assets/") and (
            bundle / url.path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / url.path[1:])
        elif url.path == "/api/v1/external-services/usage":
            params = parse_qs(url.query)
            empty = params.get("state") == ["unknown"]
            route.fulfill(
                json={
                    "items": [] if empty else [usage_row],
                    "total_count": 0 if empty else 1,
                    "next_cursor": None,
                }
            )
        elif url.path in responses:
            route.fulfill(json=responses[url.path])
        elif url.path == "/api/v1/stream":
            route.fulfill(status=204)
        elif url.path in ("/favicon.ico", "/favicon.svg"):
            route.fulfill(status=404)
        else:
            errors.append(url.path)
            route.abort()

    context.route("**/*", intercept)
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    page.goto("https://settings.invalid/settings/appearance")
    theme = page.get_by_role("group", name="界面主题")
    expect(theme).to_be_visible()
    theme.get_by_role("button", name="浅色主题").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    theme.get_by_role("button", name="跟随系统主题").click()
    expect(theme.get_by_role("button", name="跟随系统主题")).to_have_attribute(
        "aria-pressed", "true"
    )
    theme.get_by_role("button", name="深色主题").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.reload()
    expect(theme.get_by_role("button", name="深色主题")).to_have_attribute(
        "aria-pressed", "true"
    )
    assert page.locator("html").get_attribute("data-density") is None
    nav = page.get_by_role("navigation", name="设置分区")
    external = nav.get_by_role("link", name="外部服务")
    live = nav.get_by_role("link", name="直播自动处理")
    toggle = nav.get_by_role("button")
    expect(page.get_by_role("region", name="自动调用")).to_be_visible()
    if width < 900:
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(live).not_to_be_visible()
        toggle.click()
        external.focus()
        page.keyboard.press("Escape")
        expect(toggle).to_be_focused()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        toggle.click()
        if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
            page.screenshot(
                path=Path(output) / f"sections-{width}.png", animations="disabled"
            )
    else:
        expect(toggle).not_to_be_visible()
        menu = nav.bounding_box()
        panel = page.get_by_role("region", name="自动调用").bounding_box()
        assert menu and panel and menu["x"] + menu["width"] < panel["x"]
    expect(external).to_have_attribute("aria-current", "page")
    expect(nav.get_by_role("link", name="外观")).to_have_count(0)
    expect(live).to_have_count(0)
    # 仅扩充测试页面中的导航列表，检查模块增多后末项仍可滚动到达。
    assert external.evaluate("""link => {
      const list = link.parentElement;
      const extra = Array.from({ length: 30 }, () => link.cloneNode(true));
      list.append(...extra);
      list.scrollTop = list.scrollHeight;
      const fits = list.scrollTop > 0 && list.scrollWidth <= list.clientWidth + 1 &&
        list.lastElementChild.getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom + 1;
      extra.forEach(node => node.remove());
      list.scrollTop = 0;
      return fits;
    }""")
    external.click()
    if width < 900:
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_have_text("外部服务")
    expect(page.get_by_role("region", name="自动调用")).to_be_visible()
    expect(page.get_by_text("后台已加载", exact=True)).to_be_visible()
    expect(page.get_by_text("Longbridge（长桥）", exact=True)).not_to_be_visible()
    advanced = page.get_by_role("button", name="更多设置", exact=True)
    expect(advanced).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_role("button", name="版本历史")).not_to_be_visible()
    expect(page.get_by_role("button", name="模型设置")).not_to_be_visible()
    allow = page.get_by_role("switch", name="允许付费调用")
    expect(allow).to_have_count(0)
    expect(page.get_by_role("textbox", name="每日上限（元）")).to_have_count(0)
    expect(page.get_by_role("heading", name="调用账单")).to_have_count(0)
    expect(
        page.get_by_role("paragraph")
        .filter(has_text="真实费用汇总和逐笔调用记录在")
        .get_by_role("link", name="调用账单")
    ).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("#app-workspace").evaluate(
        "el => el.scrollWidth <= el.clientWidth + 1"
    )
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(
            path=Path(output) / f"settings-{width}-dark.png", animations="disabled"
        )
        theme.get_by_role("button", name="浅色主题").click()
        page.screenshot(
            path=Path(output) / f"settings-{width}.png", animations="disabled"
        )
    expect(page.get_by_role("button", name="保存设置")).not_to_be_visible()
    advanced.click()
    expect(advanced).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_text("Longbridge（长桥）", exact=True)).to_be_visible()
    page.get_by_role("button", name="Tushare 详情").click()
    expect(page.get_by_role("dialog", name="Tushare")).to_be_visible()
    page.get_by_role("dialog").get_by_role("button", name="完成").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="DeepSeek ASR 详情").click()
    expect(page.get_by_role("heading", name="运行配置")).to_be_visible()
    expect(page.get_by_role("dialog").get_by_text("后台已使用 V1")).to_be_visible()
    expect(page.get_by_label("更换 API Key")).to_have_count(0)
    dialog = page.get_by_role("dialog")

    def check_size(desktop_width: int, fullscreen: bool = False) -> None:
        actual = dialog.evaluate("el => [el.offsetWidth, el.offsetHeight]")
        assert dialog.evaluate("""el => [...el.querySelectorAll('[data-dialog-section]')]
          .every(section => section.scrollWidth <= section.clientWidth + 1)"""), actual
        if width < 640 and fullscreen:
            assert actual == [width, height], actual
        else:
            assert actual[0] == min(width - 24, desktop_width), actual
            assert actual[1] <= height - 24, actual

    check_size(1000, True)
    assert dialog.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
    dialog.get_by_role("button", name="关闭").click()
    page.get_by_role("button", name="模型设置").click()
    check_size(840, True)
    assert dialog.evaluate("""el => {
      const body = el.querySelector('[data-dialog-section="body"]');
      const search = el.querySelector('[aria-label="搜索模型场景"]');
      const filter = el.querySelector('[aria-label="场景筛选"]');
      const spacer = document.createElement("div");
      spacer.style.height = "150vh";
      body.append(spacer);
      const positions = () => [search, filter].map(n => n.getBoundingClientRect().top);
      const before = positions();
      body.scrollTop = 300;
      const fixed = body.scrollTop > 0 && positions().every((y, i) => y === before[i]);
      spacer.remove();
      return fixed;
    }""")
    dialog.get_by_label("场景筛选").select_option("planned")
    expect(dialog.get_by_text("没有匹配的场景")).to_be_visible()
    dialog.get_by_label("场景筛选").select_option("pilot")
    dialog.get_by_role("button", name="实时财经逐字稿候选校对").click()
    expect(dialog.get_by_label("默认模型")).to_have_value("flash")
    expect(dialog.get_by_text("人工对照评测")).not_to_be_visible()
    check_size(840, True)
    dialog.get_by_text("参数与评测", exact=True).click()
    expect(dialog.get_by_text("人工对照评测")).to_be_visible()
    check_size(840, True)
    dialog.get_by_role("button", name="返回设置").click()
    page.get_by_role("button", name="更换密钥").click()
    expect(page.get_by_label("DeepSeek API Key")).to_have_attribute("type", "password")
    expect(page.get_by_label("DeepSeek API Key")).to_have_value("")
    check_size(480)
    page.get_by_role("dialog").get_by_role("button", name="取消").click()

    for name in ("DeepSeek 服务", "财经数据服务"):
        title = page.get_by_role("heading", name=name, exact=True)
        expect(title.locator('svg[aria-hidden="true"]')).to_be_visible()
    source = page.get_by_text("A 股数据源（必选其一）", exact=True)
    expect(source.locator('svg[aria-hidden="true"]')).to_be_visible()
    for name in ("DeepSeek ASR", "Longbridge（长桥）"):
        service = page.get_by_text(name, exact=True).locator("../..")
        expect(service.locator('svg[aria-hidden="true"]').first).to_be_visible()
    expect(page.get_by_role("radio", name="同花顺 Financial-API")).to_be_checked()
    page.get_by_role("button", name="Longbridge（长桥） 配置凭据").click()
    for field in ("App Key", "App Secret", "Access Token"):
        expect(dialog.get_by_label(field, exact=True)).to_have_attribute(
            "type", "password"
        )
    expect(dialog.get_by_role("button", name="保存凭据")).to_be_disabled()
    assert dialog.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
    dialog.get_by_role("button", name="取消").click()
    page.get_by_role("radio", name="Tushare").click()
    expect(page.get_by_role("radio", name="同花顺 Financial-API")).not_to_be_checked()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("switch", name="DeepSeek ASR 允许调用").click()
    expect(page.get_by_text("有未保存的修改")).to_be_visible()
    expect(page.get_by_role("button", name="保存设置")).to_be_in_viewport()
    draft = page.get_by_role("region", name="设置修改")
    assert draft.evaluate("""bar => {
      const ws = document.getElementById('app-workspace');
      const spacer = document.createElement('div');
      spacer.style.height = '150vh';
      bar.before(spacer);
      const start = ws.scrollTop;
      ws.scrollTop = 200;
      const delta = ws.getBoundingClientRect().bottom - bar.getBoundingClientRect().bottom;
      spacer.remove();
      ws.scrollTop = start;
      return Math.abs(delta) < 1 && bar.scrollWidth <= bar.clientWidth + 1;
    }""")
    advanced.click()
    expect(page.get_by_text("已限制 DeepSeek ASR", exact=False)).to_be_visible()
    page.get_by_role("button", name="保存设置").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    check_size(400)
    dims = page.evaluate("() => [innerWidth, document.documentElement.scrollWidth]")
    assert dims[1] <= dims[0], dims
    page.get_by_role("dialog").get_by_role("button", name="取消", exact=True).click()
    page.get_by_role("button", name="放弃修改").click()
    page.get_by_role("dialog").get_by_role("button", name="放弃修改").click()
    expect(page.get_by_text("有未保存的修改")).not_to_be_visible()
    if width < 900:
        toggle.click()
    nav.get_by_role("link", name="调用账单").click()
    expect(page.get_by_role("heading", name="调用账单")).to_be_visible()
    expect(page.get_by_text("今日入账", exact=True)).to_be_visible()
    expect(page.get_by_text("本月入账", exact=True)).to_be_visible()
    records = page.get_by_role("region", name="调用记录")
    expect(records.get_by_text("0.008 CNY", exact=False)).to_be_visible()
    expect(records.get_by_role("link", name="直播音频转写")).to_have_attribute(
        "href", "/tasks/00000000-0000-4000-8000-000000000101"
    )
    if width >= 1440:
        check_columns(records.locator("thead"))
    records.get_by_role("button", name="调用日期").click()
    calendar = page.get_by_label("调用日期（北京时间）")
    calendar.get_by_label("开始日期").fill("2026-12-01")
    calendar.get_by_label("结束日期").fill("2026-12-21")
    expect(calendar.get_by_label("开始日期")).to_have_value("2026-12-01")
    expect(calendar.get_by_label("结束日期")).to_have_value("2026-12-21")
    calendar.get_by_role("button", name="应用").click()
    expect(records.get_by_role("button", name="调用日期")).to_contain_text("2026-12-01")
    records.get_by_label("任务类型").select_option("live_segment.asr")
    records.get_by_label("供应商").select_option("deepseek")
    records.get_by_label("结算状态").select_option("unknown")
    expect(records.get_by_text("没有匹配的调用记录")).to_be_visible()
    records.get_by_role("button", name="清除筛选").first.click()
    expect(records.get_by_text("0.008 CNY", exact=False)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(
            path=Path(output) / f"billing-{width}.png", animations="disabled"
        )
    assert not errors, errors
    print(f"{width}×{height} 分区导航、调用账单、更多设置、保存确认及布局通过")
    context.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in ((1440, 900), (768, 1024), (390, 844), (320, 640)):
                verify(browser, width, height)
        finally:
            browser.close()
