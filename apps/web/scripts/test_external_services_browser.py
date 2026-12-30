"""使用独立构建和合成响应检查系统设置及外部服务管理的桌面/手机布局。"""

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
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
        "state": "published",
        "policy": {
            "a_share_provider": "hithink",
            "paused": False,
            "disabled_provider_ids": [],
            "scope": "authorized",
            "scope_ids": [],
            "daily_limit": None,
            "monthly_limit": None,
        },
    }
    published = dict(initial)
    history = [published]
    next_revision = 1
    state = {
        "as_of": "2026-12-21T16:10:00Z",
        "pending_calls": 0,
        "unknown_calls": 0,
        "activity": [
            {
                "registration_id": MODEL_ID,
                "pending": 0,
                "unknown": 0,
                "last_success_at": "2026-12-21T00:01:00Z",
            }
        ],
        "settlements": [
            {
                "period": period,
                "currency": "CNY",
                "amount": "0.04854824",
                "tokens": 18189,
                "audio_seconds": "31.125",
                "cost_sources": [
                    {"source": "estimated", "amount": "0.008"},
                    {"source": "reported", "amount": "0.04054824"},
                ],
            }
            for period in ("day", "month")
        ],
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
                "purpose": "直播转写与作品音频转写",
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
        "published": published,
        "budget": {
            **fixtures["snapshotFixture"]["budget"],
            "day_tokens": 12345678,
            "day_audio_seconds": "36061.125",
            "revision": 1,
            "daily_limit": "2.00",
            "monthly_limit": "10.00",
        },
        "scenes": [
            {
                "code": "PT-025",
                "name": "逐字稿校对",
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
        "task_stage": "live_segment.asr",
        "content_title": "盘后复盘",
        "purpose": "business",
        "attempt_no": 2,
        "runtime_revision": 7,
        "price_versions": ["asr-202612"],
        "live_session_id": "12341234-0000-4000-8000-000000000001",
        "live_started_at": "2026-12-20T23:55:00Z",
        "settled_at": "2026-12-21T16:00:00Z",
        "cost_sources": [{"source": "estimated", "amount": "0.008"}],
        "creator_name": "测试博主",
        "state": "settled",
        "estimated_amount": "0.01",
        "actual_amount": "0.008",
        "audio_seconds": "31.125",
        "currency": "CNY",
        "created_at": "2026-12-21T00:00:00Z",
    }
    review_row = {
        **usage_row,
        "reservation_id": "fe010a71-0000-4000-8000-000000000093",
        "task_id": "eb910010-0000-4000-8000-000000000102",
        "task_kind": "prompt.test.summary",
        "task_stage": "prompt.test.summary",
        "purpose": "evaluation",
        "price_versions": ["flash-202612"],
        "cache_hit_tokens": 3200,
        "cache_miss_tokens": 6800,
        "content_title": "盘中观察与行业回顾",
        "model_id": "deepseek-flash",
        "tokens": 18189,
        "audio_seconds": None,
        "actual_amount": "0.04054824",
        "cost_sources": [{"source": "reported", "amount": "0.04054824"}],
    }
    task_id = usage_row["task_id"]
    task_path = f"/api/v1/tasks/{task_id}"
    call = {
        "id": usage_row["reservation_id"],
        "run_id": "00000000-0000-4000-8000-000000000041",
        "attempt_no": 2,
        "service": "asr",
        "provider": usage_row["provider"],
        "model_id": usage_row["model_id"],
        "model_version": None,
        "tool": None,
        "state": "settled",
        "amount": usage_row["actual_amount"],
        "estimated": False,
        "currency": "CNY",
        "audio_seconds": usage_row["audio_seconds"],
        "input_tokens": None,
        "output_tokens": None,
        "pages": None,
        "created_at": usage_row["created_at"],
    }
    empty_page = {"items": [], "next_cursor": None, "total_count": 0}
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
        **CONFIG_STATUS_API,
        "/api/v1/notifications": empty_page,
        "/api/v1/live-sessions": empty_page,
        "/api/v1/system/platform-history": {
            "items": [{"state": "confirmed", "created_at": "2026-12-29T03:00:00Z"}]
        },
        "/api/v1/system/access": {
            "created_at": "2026-12-29T01:00:00Z",
            "checked_at": "2026-12-29T01:30:00Z",
            "idle_expires_at": "2026-12-29T02:00:00Z",
            "absolute_expires_at": "2026-12-29T13:00:00Z",
            "password_authenticated": True,
            "password_required": True,
            "lan_enabled": False,
            "remote_enabled": False,
            "cookie_secure": True,
            "other_sessions": 1,
            "recent_activity": ["2026-12-29T01:20:00Z"],
        },
        task_path: {
            **fixtures["taskFixture"],
            "kind": usage_row["task_kind"],
            "state": "SUCCESS",
            "attempt_no": 2,
            "context": {"content_title": usage_row["content_title"]},
        },
        task_path + "/attempts": empty_page,
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": {**fixtures["snapshotFixture"], "budget": state["budget"]},
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/external-services": state,
        "/api/v1/external-services/financial-credentials": [
            {
                "provider": name,
                "revision": 1 if name == "hithink" else 0,
                "published_at": "2026-12-21T00:00:00Z" if name == "hithink" else None,
            }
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
    }
    bundle = Path(os.environ.get("FININTEL_UI_BUNDLE", WEB / "dist")).resolve()
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        is_mobile=width < 700,
        has_touch=width < 700,
    )
    errors: list[str] = []
    usage_queries: list[dict[str, list[str]]] = []

    def intercept(route: Route) -> None:
        nonlocal published, next_revision
        url = urlsplit(route.request.url)
        if url.netloc != "settings.invalid":
            route.abort()
            return
        if route.request.method == "POST":
            body = json.loads(route.request.post_data or "{}")
            if url.path == "/api/v1/external-services/drafts":
                draft = {
                    "revision": next_revision,
                    "published_at": None,
                    "state": "draft",
                    "created_at": "2026-12-21T00:00:00Z",
                    "base_revision": published["revision"],
                    "policy": body.get("policy", published["policy"]),
                }
                next_revision += 1
                history.append(draft)
                route.fulfill(json=draft)
                return
            if url.path.startswith(
                "/api/v1/external-services/drafts/"
            ) and url.path.endswith("/publish"):
                revision = int(url.path.split("/")[-2])
                draft = next(item for item in history if item["revision"] == revision)
                published = {
                    **draft,
                    "state": "published",
                    "published_at": "2026-12-21T00:00:00Z",
                }
                history[:] = [
                    published
                    if item["revision"] == revision
                    else {**item, "state": "retired"}
                    if item["state"] == "published"
                    else item
                    for item in history
                ]
                state["published"] = published
                state["a_share_provider"] = published["policy"].get(
                    "a_share_provider", state["a_share_provider"]
                )
                route.fulfill(json=published)
                return
            if url.path.startswith(
                "/api/v1/external-services/drafts/"
            ) and url.path.endswith("/discard"):
                revision = int(url.path.split("/")[-2])
                history[:] = [
                    {**item, "state": "discarded"}
                    if item["revision"] == revision
                    else item
                    for item in history
                ]
                route.fulfill(json={"ok": True})
                return
            route.abort()
            return
        if route.request.method != "GET":
            route.abort()
        elif url.path in (
            "/settings/appearance",
            "/settings/status",
            "/settings/runtime",
            "/settings/platforms",
            "/settings/health",
            "/settings/storage",
            "/settings/security",
            "/settings/providers",
            "/settings/billing",
        ):
            route.fulfill(path=bundle / "index.html")
        elif url.path.startswith("/assets/") and (
            bundle / url.path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / url.path[1:])
        elif url.path == "/api/v1/external-services":
            route.fulfill(
                json={
                    **state,
                    "published": published,
                    "a_share_provider": published["policy"].get(
                        "a_share_provider", state["a_share_provider"]
                    ),
                }
            )
        elif url.path == "/api/v1/external-services/versions":
            route.fulfill(json={"items": list(reversed(history))})
        elif url.path == "/api/v1/external-services/usage":
            params = parse_qs(url.query)
            usage_queries.append(params)
            empty = params.get("state") == ["unknown"]
            rows = [] if empty else [usage_row]
            if not empty and not params.get("q") and not params.get("task_kind"):
                rows.append(review_row)
            if params.get("stage"):
                rows = [
                    row for row in rows
                    if params["stage"] == [row["task_stage"]]
                    and params.get("purpose") == [row["purpose"]]
                    and params.get("currency") == [row["currency"]]
                ]
            totals = [
                {
                    "currency": "CNY",
                    "purpose": row["purpose"],
                    "calls": 1,
                    "settled": 1,
                    "pending": 0,
                    "unknown": 0,
                    "amount": row["actual_amount"],
                    "tokens": row.get("tokens"),
                    "audio_seconds": row["audio_seconds"],
                    "cost_sources": row["cost_sources"],
                    "cache_hit_tokens": row.get("cache_hit_tokens"),
                    "cache_miss_tokens": row.get("cache_miss_tokens"),
                }
                for row in rows
            ]
            route.fulfill(
                json={
                    "items": rows,
                    "totals": totals,
                    "groups": [
                        {**total, "group_id": "deepseek", "group_name": row["model_id"]}
                        for total, row in zip(totals, rows, strict=True)
                    ]
                    if params.get("group_by") == ["model"]
                    else [
                        {**total, "group_id": row["task_stage"], "group_name": row["task_stage"]}
                        for total, row in zip(totals, rows, strict=True)
                    ] if params.get("group_by") == ["stage"] else [],
                    "groups_truncated": False,
                    "total_count": len(rows),
                    "next_cursor": None,
                }
            )
        elif url.path == task_path + "/trace":
            params = parse_qs(url.query)
            if params.get("section") != ["calls"]:
                route.fulfill(json=empty_page)
            else:
                more = "cursor" not in params
                other = {**call, "id": call["run_id"], "attempt_no": 1}
                route.fulfill(
                    json={
                        "items": [other if more else call],
                        "total_count": 11,
                        "next_cursor": "more" if more else None,
                    }
                )
        elif url.path == "/api/v1/notifications/health":
            route.fulfill(
                json={
                    "status": "ok",
                    "checked_at": datetime.now(UTC).isoformat(),
                    "active": 0,
                    "critical": 0,
                    "unread": 0,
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
    external = nav.get_by_role("link", name="服务与密钥")
    status = nav.get_by_role("link", name="系统概况")
    live = nav.get_by_role("link", name="直播自动处理")
    toggle = nav.get_by_role("button")
    expect(page.get_by_role("region", name="服务与密钥")).to_be_visible()
    title = page.get_by_role("heading", name="系统设置", level=1)
    # 与同一视口下未受设置布局影响的公共页头比较，避免本页单独覆盖字号。
    assert title.evaluate("""heading => {
      const header = heading.closest('.page-header');
      const reference = header.cloneNode(true);
      document.body.append(reference);
      const size = getComputedStyle(reference.querySelector('h1')).fontSize;
      reference.remove();
      return getComputedStyle(heading).fontSize === size;
    }""")
    expect(title.locator("svg")).to_have_css("width", "20px")
    assert title.evaluate("el => !el.closest('.surface-panel')")
    compact = toggle.is_visible()
    if width >= 1200:
        assert not compact
        expect(title).to_have_css("font-size", "24px")
    if width <= 390:
        assert compact
    if compact:
        expect(toggle).to_have_attribute("aria-expanded", "false")
        heading = title.bounding_box()
        button = toggle.bounding_box()
        assert heading is not None and button is not None
        assert heading["x"] + heading["width"] <= button["x"]
        assert button["y"] <= heading["y"] < button["y"] + button["height"]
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
        panel = page.get_by_role("region", name="服务与密钥").bounding_box()
        assert menu is not None
        assert panel is not None
        assert menu["width"] == 192
        assert menu["x"] + menu["width"] + 16 == panel["x"]
        header = page.locator(".page-header").bounding_box()
        assert header is not None
        assert header["x"] == menu["x"]
        assert header["x"] + header["width"] == panel["x"] + panel["width"]
        assert header["y"] + header["height"] + 20 == panel["y"]
        assert menu["y"] == panel["y"]
    expect(external).to_have_attribute("aria-current", "page")
    expect(status).to_be_visible()
    expect(nav.get_by_role("link")).to_have_text(
        [
            "系统概况",
            "服务与密钥",
            "运行设置",
            "平台授权",
            "异常与诊断",
            "用量与费用",
            "存储与备份",
            "安全与设备",
        ]
    )
    expect(nav.get_by_role("link", name="外观")).to_have_count(0)
    expect(live).to_have_count(0)
    # 仅扩充测试页面中的导航列表，检查模块增多后末项仍可滚动到达。
    assert external.evaluate("""link => {
      const list = link.parentElement;
      const extra = Array.from({ length: 30 }, () => link.cloneNode(true));
      list.append(...extra);
      list.scrollTop = list.scrollHeight;
      const fits = list.scrollTop > 0 && list.scrollWidth <= list.clientWidth + 1 &&
        list.lastElementChild.getBoundingClientRect().bottom <=
          list.getBoundingClientRect().bottom + 1;
      extra.forEach(node => node.remove());
      list.scrollTop = 0;
      return fits;
    }""")
    external.click()
    if compact:
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_have_text("切换分区")
    expect(page.get_by_role("region", name="服务与密钥")).to_be_visible()
    expect(page.get_by_text("已生效", exact=True).first).to_be_visible()
    expect(page.get_by_text("DeepSeek ASR", exact=True)).not_to_be_visible()
    expect(page.get_by_text("Longbridge（长桥）", exact=True).filter(visible=True)).to_be_visible()
    expect(page.get_by_role("button", name="更多设置")).to_have_count(0)
    expect(page.get_by_role("button", name="模型设置")).to_have_count(0)
    expect(page.get_by_role("switch")).to_have_count(0)
    expect(page.get_by_role("heading", name="用量与费用")).to_have_count(0)
    expect(page.get_by_text("真实费用汇总和逐笔调用记录在")).to_have_count(0)
    expect(
        page.get_by_role("region", name="服务与密钥").get_by_role(
            "link", name="用量与费用"
        )
    ).to_have_count(0)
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

    def switch_section(name: str) -> None:
        if toggle.is_visible() and toggle.get_attribute("aria-expanded") != "true":
            toggle.click()
        link = nav.get_by_role("link", name=name, exact=True)
        link.click()
        expect(nav.locator('a[aria-current="page"]')).to_have_text(name)
        if toggle.is_visible():
            expect(toggle).to_have_text("切换分区")
            expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(page.get_by_role("tab", name="系统设置", exact=True)).to_have_count(1)

    def capture(name: str) -> None:
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#app-workspace").evaluate(
            "el=>el.scrollWidth<=el.clientWidth+1"
        )
        if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
            page.screenshot(
                path=Path(output) / f"{name}-{width}.png", animations="disabled"
            )

    expect(page.get_by_role("button", name="保存设置", exact=True)).to_have_count(0)
    expect(page.get_by_role("radio")).to_have_count(0)
    page.get_by_text("接口与计费 · ", exact=False).click()
    expect(page.get_by_text("DeepSeek ASR", exact=True)).to_be_visible()
    page.get_by_text("接口与计费详情").first.click()
    expect(page.get_by_text("最近真实成功", exact=True).first).to_be_visible()
    expect(page.get_by_text("历史调用", exact=False).first).to_be_visible()
    expect(page.get_by_label("每小时价格（元）", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="编辑运行参数")).to_have_count(0)
    expect(page.get_by_role("heading", name="服务与密钥", exact=True)).to_be_visible()
    asr = page.get_by_role("button", name="DeepSeek ASR 编辑参数")
    asr.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("后台已使用 V1")).to_be_visible()
    rate = dialog.get_by_label("每小时价格（元）", exact=True)
    previous_rate = rate.input_value()
    rate.fill("1.2")
    expect(dialog.get_by_text("未发布修改", exact=False)).to_be_visible()
    page.keyboard.press("Escape")
    expect(asr).to_be_focused()
    expect(page.get_by_text("有未发布参数", exact=True)).to_be_visible()
    page.reload()
    page.get_by_text("接口与计费 · ", exact=False).click()
    expect(page.get_by_text("有未发布参数", exact=True)).to_be_visible()
    asr.click()
    expect(rate).to_have_value("1.2")
    dialog.get_by_role("button", name="重置参数").click()
    expect(rate).to_have_value(previous_rate)
    expect(page.get_by_text("有未发布参数", exact=True)).to_have_count(0)
    capture("service-details")

    def check_size(desktop_width: int) -> None:
        actual = dialog.evaluate("el => [el.offsetWidth, el.offsetHeight]")
        assert dialog.evaluate("""el => [...el.querySelectorAll('[data-dialog-section]')]
          .every(section => section.scrollWidth <= section.clientWidth + 1)"""), actual
        assert actual == [
            width - 16 if width < 640 else min(width - 16, desktop_width),
            height,
        ], actual

    check_size(672)
    if width < 640:
        # 右侧抽屉保留 16px 蒙层，点按后还焦，再次打开仍可用 Esc 退出。
        page.mouse.click(8, height // 2)
        expect(asr).to_be_focused()
        asr.click()
        expect(rate).to_have_value(previous_rate)
    page.keyboard.press("Escape")
    page.get_by_role("button", name="DeepSeek 管理密钥", exact=True).click()
    expect(page.get_by_label("DeepSeek API Key")).to_have_attribute("type", "password")
    expect(page.get_by_label("DeepSeek API Key")).to_have_value("")
    check_size(480)
    page.get_by_role("dialog").get_by_role("button", name="取消").click()

    page.get_by_role("button", name="切换来源").click()
    expect(page.get_by_text("已发布 V0", exact=True)).to_be_visible()
    source = page.get_by_role("group", name="A 股数据源（必选其一）")
    expect(source).to_be_visible()
    expect(page.get_by_role("heading", name="财经数据")).to_be_visible()
    expect(page.get_by_role("radio", name="同花顺 Financial-API")).to_be_checked()
    expect(page.get_by_text("港美股只读 · 不计费")).to_be_visible()
    page.get_by_role("button", name="Longbridge（长桥） 管理密钥").click()
    for field in ("App Key", "App Secret", "Access Token"):
        expect(dialog.get_by_label(field, exact=True)).to_have_attribute(
            "type", "password"
        )
    if width == 1440:
        only_here = "fixture-dialog-memory-only"
        secret = dialog.get_by_label("App Secret", exact=True)
        secret.fill(only_here)
        page.set_viewport_size({"width": 390, "height": 844})
        expect(secret).to_have_value(only_here)
        assert page.evaluate(
            "marker => [localStorage,sessionStorage].every(s => "
            "!JSON.stringify(s).includes(marker))",
            only_here,
        )
        dialog.get_by_role("button", name="取消").click()
        page.set_viewport_size({"width": width, "height": height})
        page.get_by_role("button", name="Longbridge（长桥） 管理密钥").click()
        expect(secret).to_have_value("")
    expect(dialog.get_by_role("button", name="保存凭据")).to_be_disabled()
    assert dialog.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
    dialog.get_by_role("button", name="取消").click()
    page.get_by_role("radio", name="Tushare").click()
    expect(page.get_by_role("radio", name="同花顺 Financial-API")).not_to_be_checked()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.get_by_text("未保存修改", exact=True)).to_be_visible()
    if width == 1440:
        page.set_viewport_size({"width": 390, "height": 844})
        page.reload()
        expect(page.get_by_role("radio", name="Tushare")).to_be_checked()
        expect(page.get_by_text("未保存修改", exact=True)).to_be_visible()
        assert published["revision"] == 0 and next_revision == 1
        page.set_viewport_size({"width": width, "height": height})
    expect(page.get_by_role("button", name="保存设置", exact=True)).to_be_in_viewport()
    page.get_by_role("button", name="保存设置", exact=True).click()
    expect(page.get_by_text("设置已保存并发布为 V1", exact=False)).to_be_visible()
    page.get_by_role("button", name="切换来源").click()
    expect(
        page.get_by_role("button", name="打开版本历史，当前为已发布 V1")
    ).to_be_visible()
    assert published["policy"]["a_share_provider"] == "tushare"
    page.get_by_role("button", name="打开版本历史").click()
    history_dialog = page.get_by_role("dialog", name="版本历史")
    expect(history_dialog).to_be_visible()
    history_dialog.evaluate(
        "el => Promise.all(el.getAnimations().map(a => a.finished))"
    )
    sheet = history_dialog.bounding_box()
    assert sheet is not None
    assert abs(sheet["x"] + sheet["width"] - width) < 1, sheet
    assert abs(sheet["width"] - min(width - 16, 440)) < 1, sheet
    expect(history_dialog.get_by_role("button", name="已发布 V1")).to_be_visible()
    history_dialog.get_by_role("button", name="历史版本 V0").click()
    expect(page.get_by_text("当前为历史版本 V0。")).to_be_visible()
    expect(page.get_by_role("radio", name="同花顺 Financial-API")).to_be_checked()
    page.get_by_role("button", name=re.compile("^打开版本历史")).click()
    history_dialog = page.get_by_role("dialog", name="版本历史")
    history_dialog.get_by_role("button", name="已发布 V1").click()
    expect(page.get_by_role("radio", name="Tushare")).to_be_checked()
    if width in (1440, 390):
        # 保留已发布 V1、历史 V0，另补 18 份未发布草稿，在第二页连续丢弃。
        history.extend(
            {
                **initial,
                "revision": revision,
                "state": "draft",
                "base_revision": 1,
                "created_at": "2026-12-21T00:00:00Z",
            }
            for revision in range(2, 20)
        )
        page.reload()
        page.get_by_role("button", name="切换来源").click()
        switch = page.get_by_role("button", name=re.compile("^打开版本历史"))
        switch.click()
        history_dialog.get_by_role("button", name="下一页").click()
        current = history_dialog.get_by_role("button", name="草稿 V4", exact=True)
        current.click()
        expect(switch).to_have_accessible_name("打开版本历史，当前为草稿 V4")
        page.set_viewport_size(
            {"width": 390 if width == 1440 else 1440, "height": height}
        )
        page.reload()
        expect(switch).to_have_accessible_name("打开版本历史，当前为草稿 V4")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert published["revision"] == 1 and next_revision == 2
        page.set_viewport_size({"width": width, "height": height})
        switch.click()
        history_dialog.evaluate(
            "el => Promise.all(el.getAnimations().map(a => a.finished))"
        )
        body = history_dialog.locator('[data-dialog-section="body"]')
        for revision in (5, 4):
            expect(current).to_have_attribute("aria-pressed", "true")
            row = history_dialog.get_by_role("button", name=f"丢弃 V{revision} 草稿")
            row.evaluate("el => el.scrollIntoView({block:'center'})")
            top = body.evaluate("el => el.scrollTop")
            assert top > 0
            row.click()
            confirm = page.get_by_role("dialog", name=f"丢弃草稿 V{revision}？")
            confirm.get_by_role("button", name="确认丢弃").click()
            expect(confirm).to_have_count(0)
            expect(history_dialog.get_by_role("status")).to_contain_text(
                f"已丢弃草稿 V{revision}"
            )
            expect(row).to_have_count(0)
            expect(history_dialog.get_by_role("navigation")).to_contain_text(
                "第 2 / 2 页"
            )
            assert abs(body.evaluate("el => el.scrollTop") - top) < 1
        expect(
            history_dialog.get_by_role("button", name="已发布 V1")
        ).to_have_attribute("aria-pressed", "true")
        page.keyboard.press("Escape")
        expect(switch).to_have_accessible_name("打开版本历史，当前为已发布 V1")
        expect(page.get_by_role("radio", name="Tushare")).to_be_checked()
        print(f"{width}×{height} 调用策略抽屉跨页定位、连续丢弃、选择与滚动位置通过")
    dims = page.evaluate("() => [innerWidth, document.documentElement.scrollWidth]")
    assert dims[1] <= dims[0], dims
    switch_section("系统概况")
    expect(page.get_by_role("heading", name="系统概况")).to_be_visible()
    expect(page.get_by_role("link",name="配置未齐")).to_be_visible()
    expect(page.get_by_role("region", name="常用配置")).to_have_count(0)
    expect(page.get_by_text("324.0 GiB", exact=True)).to_be_visible()
    expect(asr).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("管理密钥|切换来源"))).to_have_count(0)
    expect(page.get_by_text("录制和已有内容仍可使用", exact=False)).to_be_visible()
    capture("status")
    page.get_by_role("link", name="查看服务").click()
    manage = page.get_by_role("button", name=re.compile("管理密钥")).and_(
        page.locator("[data-service-target]:focus")
    )
    expect(manage).to_be_focused()
    expect(dialog).to_have_count(0)
    page.get_by_role("link", name="返回系统概况").click()
    expect(page.get_by_text("剩余空间", exact=True)).to_be_visible()
    switch_section("运行设置")
    expect(page.get_by_text("4 场", exact=True)).to_be_visible()
    capture("runtime")
    for label in ("开播检测间隔", "同时转写的音频", "分析失败后重试"):
        edit = page.get_by_role("button", name="修改" + label)
        edit.click()
        field = page.get_by_role("spinbutton", name=label)
        expect(field).to_be_focused()
        field.fill("99")
        expect(page.get_by_role("button", name="保存", exact=True)).to_be_disabled()
        page.keyboard.press("Escape")
        expect(edit).to_be_focused()
    page.get_by_role("button", name="查看原因").click()
    expect(page.get_by_text("此处不会重启服务", exact=False)).to_be_visible()
    page.get_by_text("更多运行规则").click()
    expect(page.get_by_text("费用待核实的请求不重发", exact=False)).to_be_visible()
    switch_section("平台授权")
    expect(page.get_by_role("heading", name="平台授权")).to_be_visible()
    capture("platforms")
    page.get_by_role("button", name="B站授权详情").click()
    expect(page.get_by_text("该平台暂无启用的直播监控。")).to_be_visible()
    page.get_by_text("扫码历史", exact=True).click()
    expect(page.get_by_text("已确认", exact=True)).to_be_visible()
    page.get_by_text("请求与限制", exact=True).click()
    expect(page.get_by_text("没有可查看的直播场次。")).to_be_visible()
    switch_section("异常与诊断")
    page.get_by_role("button", name="本机自检", exact=True).click()
    expect(page.get_by_text("当前巡检未发现待处理异常。")).to_be_visible()
    capture("health")
    page.get_by_text("已恢复记录", exact=True).click()
    expect(page.get_by_text("暂无已解除记录。")).to_be_visible()
    switch_section("存储与备份")
    expect(
        page.get_by_text("已登记媒体", exact=False)
    ).to_contain_text("420.0 GiB")
    for label, level in (("存储与备份", 2), ("录制盘", 3), ("备份", 3)):
        expect(page.get_by_role("heading", name=label, exact=True, level=level)).to_have_css(
            "font-size", "14px"
        )
    capture("storage")
    page.get_by_text("保留规则", exact=True).click()
    expect(page.get_by_text("音视频保留 7 天", exact=False)).to_be_visible()
    page.get_by_role("button", name=re.compile("清理预览")).click()
    expect(page.get_by_text("没有可查看的直播场次。")).to_be_visible()
    page.get_by_role("button", name="查看详情", exact=True).click()
    expect(page.get_by_text("最近恢复任务")).to_be_visible()
    expect(page.get_by_text("恢复验证尚无", exact=False)).to_be_visible()
    capture("backups")
    page.get_by_text("备份规则与目标", exact=True).click()
    expect(page.get_by_text("保留 7 份日备份、4 份周备份", exact=False)).to_be_visible()
    switch_section("安全与设备")
    expect(page.get_by_role("button", name="退出登录")).to_be_visible()
    expect(page.get_by_text("密码登录", exact=False)).to_be_visible()
    capture("security")
    page.get_by_role("button",name="退出登录").click()
    expect(page.get_by_role("button",name="确认退出")).to_be_visible()
    page.get_by_role("button",name="取消",exact=True).click()
    expect(page.get_by_role("button",name="退出登录")).to_be_focused()
    page.get_by_role("button", name="查看", exact=True).click()
    expect(page.get_by_text("上次活动", exact=True)).to_be_visible()
    switch_section("用量与费用")
    expect(page.get_by_role("heading", name="用量与费用")).to_be_visible()
    expect(page.get_by_text("今日费用", exact=True)).to_be_visible()
    expect(page.get_by_text("本月费用", exact=True)).to_be_visible()
    summary = page.get_by_role("region", name="用量与费用")
    expect(summary.get_by_text("待对账 0 笔", exact=True)).to_have_count(0)
    expect(page.get_by_label("费用日期范围")).to_have_value("今天")
    page.get_by_label("费用日期范围").select_option(label="近 7 天")
    expect(page.get_by_label("费用日期范围")).to_have_value("近 7 天")
    purpose = page.get_by_role("button", name=re.compile("语音转写.*1 笔"))
    purpose.click()
    entry = page.locator("summary").filter(has_text="测试博主 · 盘后复盘")
    entry.click()
    expect(page.get_by_text("计价版本 · asr-202612", exact=True)).to_be_visible()
    assert usage_queries[-1].get("purpose") == ["business"]
    assert usage_queries[-1].get("state") == ["settled"]
    assert usage_queries[-1].get("currency") == ["CNY"]
    capture("billing-purpose")
    purpose.click()
    expect(summary.get_by_text("已结算 · 2026/12/22", exact=True)).to_be_visible()
    assert summary.evaluate("el => el.scrollWidth <= el.clientWidth")
    capture("billing-overview")
    summary.get_by_role("button", name="查看精确值").click()
    expect(summary.get_by_text("¥0.04854824", exact=True)).to_have_count(2)
    summary.get_by_role("button", name="简洁显示").click()
    summary.get_by_role("button", name="费用提醒", exact=True).click()
    day_line = summary.get_by_label("今日提醒线（CNY）")
    day_line.fill("0.04854825")
    apply_line = summary.get_by_role("button", name="保存提醒")
    apply_line.click()
    alert_link = page.get_by_role("link", name=re.compile("费用提醒 · 今日 CNY"))
    expect(alert_link).to_have_count(0)
    summary.get_by_role("button", name="费用提醒", exact=True).click()
    day_line.fill("0.04854824")
    apply_line.click()
    expect(alert_link).to_be_visible()
    assert summary.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.reload()
    expect(alert_link).to_be_visible()
    summary.get_by_role("button", name="费用提醒", exact=True).click()
    expect(day_line).to_have_value("0.04854824")
    day_line.fill("")
    apply_line.click()
    expect(alert_link).to_have_count(0)
    expect(summary.get_by_role("button",name="查看待核实费用")).to_have_count(0)
    page.goto("https://settings.invalid/settings/billing?tab=unknown")
    expect(page.get_by_text("暂无待核实费用。")).to_be_visible()
    expect(page.get_by_label("结算状态")).to_have_count(0)
    assert usage_queries[-1].get("state") == ["unknown"]
    page.get_by_role("button", name="调用明细", exact=True).click()
    records = page.get_by_role("region", name="调用记录")
    records.get_by_text("查看筛选范围合计与分组", exact=True).click()
    table = records.get_by_role("table", name="调用记录")
    breakdown = records.get_by_role("region", name="费用构成")
    expect(breakdown.get_by_text("评测调用 · CNY", exact=True)).to_be_visible()
    expect(breakdown.get_by_text("缓存命中 3,200", exact=False)).to_be_visible()
    grouping = breakdown.get_by_label("费用分组")
    grouping.select_option("model")
    expect(
        breakdown.get_by_text("deepseek · deepseek-tools-asr", exact=False)
    ).to_be_visible()
    assert breakdown.evaluate("el => el.scrollWidth <= el.clientWidth")
    grouping.select_option("")
    expect(
        breakdown.get_by_text("deepseek · deepseek-tools-asr", exact=False)
    ).to_have_count(0)
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(
            path=Path(output) / f"settlements-{width}.png", animations="disabled"
        )

    expect(table.get_by_text("¥0.008", exact=True)).to_be_visible()
    expect(table.get_by_text("音频 31.1 秒", exact=False)).to_be_visible()
    expect(records.get_by_text("¥0.01", exact=True)).to_have_count(0)
    task_record = records.get_by_role("link", name="盘后复盘")
    expect(task_record).to_have_attribute(
        "href", "/tasks/00000000-0000-4000-8000-000000000101"
    )
    expect(task_record.get_by_text("盘后复盘", exact=True)).to_be_visible()
    expect(task_record.get_by_text("直播转写 · 测试博主", exact=True)).to_be_visible()
    expect(task_record.get_by_text("#00000000", exact=True)).to_be_visible()
    expect(records.get_by_text("盘后复盘 · 测试博主")).to_have_count(0)
    review = records.get_by_role("row").filter(has_text="deepseek-flash")
    expect(review.get_by_text("¥0.0405", exact=True)).to_be_visible()
    page.get_by_role("button", name="查看精确值").click()
    expect(review.get_by_text("¥0.04054824", exact=True)).to_be_visible()
    expect(table.get_by_text("音频 31.125 秒", exact=False)).to_be_visible()
    expect(summary).to_have_count(0)
    expect(breakdown.get_by_text("¥0.04054824", exact=True)).to_be_visible()
    assert records.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="简洁显示").click()
    expect(review.get_by_text("¥0.0405", exact=True)).to_be_visible()
    records.get_by_text("查看筛选范围合计与分组", exact=True).click()
    for text in ["已结算", "deepseek-flash", "18,189 Token", "按供应商报告用量计价"]:
        assert review.get_by_text(text, exact=False).evaluate(
            """(el, text) => {
            const node = [...el.childNodes].find(n => n.nodeValue?.includes(text));
            if (!node) return false;
            const range = document.createRange();
            range.selectNodeContents(node);
            return range.getClientRects().length === 1;
        }""",
            text,
        ), text
    assert records.locator("[data-billing-call]").evaluate_all("""links =>
        links.length === 2 && links.every(link => {
            const [id, action] = link.children;
            return id.offsetTop === action.offsetTop &&
                link.getBoundingClientRect().right <= link.closest("td").getBoundingClientRect().right;
        })""")
    assert records.evaluate("el => el.scrollWidth <= el.clientWidth")
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        records.locator("table").screenshot(
            path=Path(output) / f"billing-table-{width}.png", animations="disabled"
        )
    if width >= 1440:
        check_columns(records.locator("thead"))
    theme.get_by_role("button", name="浅色主题").click()
    detail = (
        table.get_by_role("row")
        .filter(has_text="盘后复盘")
        .get_by_role("button", name=re.compile("计价明细"))
    )
    detail.click()
    evidence = page.get_by_role("dialog", name="计价明细")
    expect(evidence.get_by_text("asr-202612", exact=True)).to_be_visible()
    expect(evidence.get_by_text("未取得扣款凭证", exact=False)).to_be_visible()
    expect(evidence.get_by_role("button", name="复制场次编号")).to_be_visible()
    assert evidence.evaluate("el => el.scrollWidth <= el.clientWidth")
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(
            path=Path(output) / f"bill-evidence-{width}.png", animations="disabled"
        )
    page.keyboard.press("Escape")
    expect(detail).to_be_focused()
    task_record.click()
    page.get_by_role("link", name="返回账单").click()
    expect(task_record).to_be_focused()
    expect(task_record).to_be_in_viewport()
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
    expect(table.get_by_text("¥0.008", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(
            path=Path(output) / f"billing-{width}.png", animations="disabled"
        )
    usage_queries.clear()
    page.goto(f"https://settings.invalid/settings/billing?task={task_id}")
    remove = records.get_by_role("button", name="移除任务范围")
    expect(remove).to_be_visible()
    records.get_by_label("结算状态").select_option("unknown")
    expect(records.get_by_text("没有匹配的调用记录")).to_be_visible()
    expect(remove).to_be_visible()
    records.get_by_role("button", name="清除筛选").first.click()
    expect(table.get_by_text("¥0.008", exact=True)).to_be_visible()
    assert usage_queries and all(
        item.get("q") == [task_id] and item.get("task_id") == [task_id]
        for item in usage_queries
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(
            path=Path(output) / f"billing-scope-{width}.png", animations="disabled"
        )
    remove.click()
    expect(remove).to_have_count(0)
    expect(page).to_have_url("https://settings.invalid/settings/billing?tab=calls")
    records.get_by_role("row").filter(has_text="盘后复盘").get_by_role(
        "link", name=re.compile("定位调用")
    ).click()
    drawer = page.get_by_role("dialog", name="更多详情")
    target = drawer.get_by_text("账单对应调用 · 第 2 次尝试", exact=False)
    expect(target).to_be_focused()
    expect(target).to_be_in_viewport()
    expect(drawer.get_by_role("button", name="关闭", exact=True)).to_be_in_viewport()
    expect(drawer.get_by_text("第 2 / 2 页", exact=False)).to_be_visible()
    assert drawer.evaluate("element => element.scrollWidth <= element.clientWidth")
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(
            path=Path(output) / f"billing-call-{width}.png", animations="disabled"
        )
    drawer.get_by_role("link", name="查看该笔预留").click()
    expect(page).to_have_url(
        f"https://settings.invalid/settings/billing?reservation={MODEL_ID}"
    )
    expect(records.get_by_role("button", name="移除预留范围")).to_be_visible()
    expect(records.get_by_role("link", name="盘后复盘")).to_be_visible()
    assert not errors, errors
    print(f"{width}×{height} 分区导航、用量与费用、策略保存发布、版本历史及布局通过")
    context.close()


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in ((1440, 900), (768, 1024), (390, 844), (320, 640)):
                verify(browser, width, height)
        finally:
            browser.close()
