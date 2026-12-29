"""使用离线构建及合成接口验证提示词工作区的桌面、手机布局。"""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Locator, Page, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
TEMPLATE = "00000000-0000-4000-8000-000000000025"
VERSION = "00000000-0000-4000-8000-000000000125"
DRAFT = "00000000-0000-4000-8000-000000000225"


def close_by_overlay(page: Page, sheet: Locator, trigger: Locator, width: int) -> None:
    sheet.evaluate("""async el => {
        await Promise.all(el.getAnimations().map(a => a.finished));
        window.sheetExit = [];
        for (const node of [el, document.querySelector('.fi-dialog-overlay')]) {
            node.addEventListener('animationend', event => {
                if (event.target === node) window.sheetExit.push(event.animationName);
            });
        }
    }""")
    box = sheet.bounding_box()
    assert box and box["x"] >= 15, box
    if width < 700:
        page.touchscreen.tap(6, 200)
    else:
        page.mouse.click(6, 200)
    expect(sheet).to_have_count(0)
    expect(page.locator(".fi-dialog-overlay")).to_have_count(0)
    expect(trigger).to_be_focused()
    if not page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        events = page.evaluate("window.sheetExit")
        assert {"fi-sheet-right-out", "fi-fade-out"}.issubset(events), events


def check_editor_return(page: Page, body: str, width: int, height: int) -> None:
    editor = page.get_by_role("textbox", name="模板正文")
    # 正文包含大量软换行。按原始行验证复位，避免相同像素偏移掩盖窄屏错位。
    start = body.index("中文测试", len(body) // 3)
    line = body[:start].count("\n") + 1
    editor.evaluate(
        """(field, [line, start]) => {
            field.focus();
            field.setSelectionRange(start, start + 4, "backward");
            field.scrollTop = field.previousElementSibling.children[line - 1].offsetTop;
        }""",
        [line, start],
    )

    def check_position() -> None:
        expect(editor).to_have_value(body)
        expect(editor).to_have_js_property("selectionStart", start)
        expect(editor).to_have_js_property("selectionEnd", start + 4)
        expect(editor).to_have_js_property("selectionDirection", "backward")
        page.wait_for_function(
            """line => {
                const field = document.querySelector('.prompt-source textarea');
                const mirror = field.previousElementSibling;
                return Math.abs(field.scrollTop - mirror.children[line - 1].offsetTop) <= 1 &&
                    Math.abs(field.scrollTop - mirror.scrollTop) <= 1;
            }""",
            arg=line,
        )

    check_position()
    page.set_viewport_size({"width": 390, "height": 844})
    expect(editor).to_be_focused()
    check_position()
    page.evaluate("""() => {
        history.pushState({}, "", "/contents");
        dispatchEvent(new PopStateEvent("popstate"));
    }""")
    expect(editor).to_have_count(0)
    page.set_viewport_size({"width": width, "height": height})
    page.get_by_role("tab", name="提示词工程", exact=True).click()
    check_position()
    expect(editor).not_to_be_focused()
    page.reload()
    check_position()
    expect(editor).not_to_be_focused()


def check_continuous_discard(page: Page) -> None:
    page.reload()
    switch = page.get_by_role("button", name=re.compile("^打开版本历史"))
    sheet = page.get_by_role("dialog", name="版本历史")
    switch.click()
    sheet.get_by_role("button", name="下一页").click()
    current = sheet.get_by_role("button", name=re.compile("^草稿 V6"))
    current.click()
    editor = page.get_by_role("textbox", name="模板正文")
    expect(editor).to_have_value("合成提示词 V6")
    switch.click()
    # 等滑入结束，避免 Playwright 重试点击时在按下前自行把目标行滚到顶部。
    sheet.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
    body = sheet.locator('[data-dialog-section="body"]')
    for discarded, revision in enumerate((8, 7, 6), 1):
        expect(current).to_have_attribute("aria-pressed", "true")
        row = sheet.get_by_role("button", name=f"丢弃 V{revision} 草稿")
        row.evaluate("el => el.scrollIntoView({block: 'center'})")
        top = body.evaluate("el => el.scrollTop")
        assert top > 0
        row.click()
        confirm = page.get_by_role("dialog", name=f"丢弃草稿 V{revision}？")
        message = (
            "丢弃后将切回当前发布版" if revision == 6 else "丢弃后仍保留当前查看的版本"
        )
        expect(confirm).to_contain_text(message)
        confirm.get_by_role("button", name="确认丢弃").click()
        expect(confirm).to_have_count(0)
        expect(sheet.get_by_role("status")).to_contain_text(f"已丢弃草稿 V{revision}")
        expect(row).to_have_count(0)
        expect(sheet.get_by_role("navigation")).to_contain_text("第 2 / 2 页")
        expect(sheet.get_by_role("listitem")).to_have_count(10 - discarded)
        after = body.evaluate("el => el.scrollTop")
        assert abs(top - after) < 1, (revision, top, after)
    expect(sheet.get_by_role("button", name="已发布 V1")).to_have_attribute(
        "aria-pressed", "true"
    )
    page.keyboard.press("Escape")
    expect(switch).to_have_accessible_name("打开版本历史，当前为已发布 V1")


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
    template = {
        "id": TEMPLATE,
        "key": "PT-025",
        "name": "逐字稿校对",
        "integration": "pilot",
        "published_version_id": VERSION,
        "revision": 1,
    }
    original = {
        "id": VERSION,
        "template_id": TEMPLATE,
        "revision": 1,
        "state": "published",
        "body": (WEB.parents[1] / "prompts/tasks/pt-025.md").read_text(),
        "model_role": "fast",
        "schema_ref": "schemas/ai/transcript-term-proposals.schema.json",
        "output_schema": {"type": "object"},
        "required_payload_keys": ["segments", "context"],
        "allowed_modes": ["pipeline"],
        "created_at": "2026-12-21T00:00:00Z",
        "change_reason": None,
        "etag": "fixture-published",
    }
    versions = [original]
    review: dict[str, object] | None = None
    responses = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/live-monitors": {"items": []},
    }
    bundle = Path(os.environ.get("PROMPTS_WEB_DIST", WEB / "dist")).resolve()
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        is_mobile=width < 700,
        has_touch=width < 700,
        color_scheme="dark" if width == 820 else "light",
        reduced_motion="reduce" if width == 820 else "no-preference",
    )
    errors: list[str] = []

    def intercept(route: Route) -> None:
        nonlocal review
        url = urlsplit(route.request.url)
        if url.netloc != "prompts.invalid":
            route.abort()
        elif url.path == "/prompts":
            route.fulfill(path=bundle / "index.html")
        elif url.path.startswith("/assets/") and (
            bundle / url.path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / url.path[1:])
        elif url.path == "/api/v1/tasks":
            params = parse_qs(url.query)
            assert params["prompt_version_id"] == [VERSION]
            assert params["prompt_usage"] in (["production"], ["review"])
            route.fulfill(
                json={
                    "items": [],
                    "total_count": 0,
                    "next_cursor": None,
                    "prompt_version_id": VERSION,
                    "prompt_usage": params["prompt_usage"][0],
                }
            )
        elif url.path == "/api/v1/prompts":
            route.fulfill(
                json={
                    "items": [{**template, "revision": versions[0]["revision"]}],
                    "next_cursor": None,
                }
            )
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/versions":
            if route.request.method == "POST":
                body = route.request.post_data_json
                assert body["base_version_id"] == VERSION
                assert body["change_reason"] == "更新提示词正文"
                draft = {
                    **original,
                    "id": DRAFT,
                    "revision": 2,
                    "state": "draft",
                    "body": body["body"],
                    "change_reason": body["change_reason"],
                    "etag": "fixture-draft",
                }
                versions.insert(0, draft)
                route.fulfill(json=draft)
            else:
                query = parse_qs(url.query)
                archived = query.get("discarded_only") == ["true"]
                rows = [v for v in versions if (v["state"] == "discarded") == archived]
                total = len(rows)
                if "cursor" in query:
                    before = int(query["cursor"][0])
                    rows = [v for v in rows if cast(int, v["revision"]) < before]
                limit = int(query["limit"][0])
                route.fulfill(
                    json={
                        "items": rows[:limit],
                        "total_count": total,
                        "next_cursor": str(rows[limit - 1]["revision"])
                        if len(rows) > limit
                        else None,
                    }
                )
        elif url.path.startswith("/api/v1/prompt-versions/") and url.path.endswith(
            "/discard"
        ):
            draft = next(v for v in versions if v["id"] == url.path.split("/")[-2])
            assert draft["state"] == "draft"
            assert route.request.headers["if-match"] == draft["etag"]
            assert route.request.post_data_json == {
                "expected_published_version_id": VERSION
            }
            draft.update(state="discarded", etag="fixture-discarded")
            route.fulfill(json={"ok": True})
        elif url.path.startswith("/api/v1/prompt-versions/"):
            route.fulfill(
                json=next(v for v in versions if v["id"] == url.path.split("/")[-1])
            )
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/runs":
            route.fulfill(
                json={
                    "items": [
                        {
                            "id": f"00000000-0000-4000-8000-{720 + i:012d}",
                            "task_code": "PT-025",
                            "provider": "deepseek",
                            "model": "deepseek-flash",
                            "state": "VALIDATED" if i != 2 else "PARTIAL",
                            "version_id": VERSION,
                            "revision": 1,
                            "created_at": f"2026-12-20T17:26:{59 - i:02d}Z",
                            "finished_at": f"2026-12-20T17:27:{20 - i:02d}Z",
                            "cost_cny": f"0.0030{74 - i}00",
                            "cost_unknown": i == 2,
                            "compiled_prompt": "编译文本示例 " + "a" * 256,
                            "task_id": None
                            if i == 2
                            else f"00000000-0000-4000-8000-{800 + i:012d}",
                            "task_kind": None if i == 2 else "live_segment.correct",
                            "content_title": None if i == 2 else "合成流",
                            "creator_name": None if i == 2 else "离线测试",
                        }
                        for i in range(12)
                    ]
                }
            )
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/preview":
            assert route.request.post_data_json["version_id"] == DRAFT
            route.fulfill(
                json={
                    "system_message": "编译预览已生成",
                    "data_message": "示例样本",
                    "schema_hash": "fixture",
                }
            )
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/samples":
            route.fulfill(
                json={
                    "items": [
                        {
                            "id": f"00000000-0000-4000-8000-{325 + i:012d}",
                            "task_code": "PT-025",
                            "content_id": TEMPLATE,
                            "content_title": "收盘复盘"
                            if not i
                            else "合成历史样本" * 8 + str(i),
                            "created_at": original["created_at"],
                            "provider": "deepseek",
                            "input_version_ids": [VERSION],
                        }
                        for i in range(11)
                    ]
                }
            )
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/tests":
            route.fulfill(json={"items": [review] if review else []})
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/test":
            data = route.request.post_data_json
            assert data["candidate_version_id"] == DRAFT
            assert data["max_cost_cny"] == "0.1"
            assert data["source_run_id"] == "00000000-0000-4000-8000-000000000325"
            assert data["review_model"] == "flash"
            side = {
                "valid": True,
                "output": {"segment_ref": "s01", "proposals": []},
                "reason": None,
                "elapsed_ms": 100,
                "model": "fixture",
                "agent_run_id": None,
                "input_tokens": 10,
                "output_tokens": 5,
                "cost_cny": "0.0001",
                "cost_unknown": False,
            }
            review = {
                "id": "00000000-0000-4000-8000-000000000425",
                "state": "SUCCESS",
                "task_code": "PT-025",
                "mode": "provider",
                "candidate_version_id": DRAFT,
                "baseline_version_id": VERSION,
                "created_at": original["created_at"],
                "reason": None,
                "result": {
                    "mode": "provider",
                    "task_code": "PT-025",
                    "sample_version_ids": [VERSION],
                    "baseline": {
                        **side,
                        "agent_run_id": "00000000-0000-4000-8000-000000000601",
                    },
                    "candidate": {
                        **side,
                        "agent_run_id": "00000000-0000-4000-8000-000000000602",
                    },
                    "safe_to_review": True,
                },
            }
            route.fulfill(
                status=202,
                json={
                    "task_id": review["id"],
                    "state": "QUEUED",
                    "status_url": "/api/v1/tasks/test",
                    "resource_id": TEMPLATE,
                    "resource_url": "/prompts",
                },
            )
        elif url.path in responses:
            route.fulfill(json=responses[url.path])
        elif url.path == "/api/v1/external-services":
            route.fulfill(
                json={
                    **cast(dict[str, object], CONFIG_STATUS_API[url.path]),
                    "scenes": [
                        {
                            "code": template["key"],
                            "name": template["name"],
                            "integration": "pilot",
                            "vision": False,
                            "defaults": {
                                "model": "flash",
                                "thinking": False,
                                "max_tokens": 393216,
                                "timeout_seconds": 180,
                                "upgrade_chars": 0,
                                "comparisons": {},
                            },
                        }
                    ],
                    "scene_spend": [
                        {
                            "code": template["key"],
                            "model": "deepseek-flash",
                            "calls": 825,
                            "tokens": 6185496,
                            "amount": "18.64260416",
                            "currency": "CNY",
                            "cost_sources": [
                                {"source": "manual_upper_bound", "amount": "0.867176"},
                                {"source": "reported", "amount": "17.77542816"},
                            ],
                        }
                    ],
                }
            )
        elif url.path in CONFIG_STATUS_API:
            route.fulfill(json=CONFIG_STATUS_API[url.path])
        elif url.path.startswith("/api/v1/external-services"):
            route.fulfill(status=503, json={})
        elif url.path == "/api/v1/stream":
            route.fulfill(status=204)
        elif url.path in ("/favicon.ico", "/favicon.svg"):
            route.fulfill(status=404)
        else:
            errors.append(url.path)
            route.abort()

    context.route("**/*", intercept)
    page = context.new_page()

    def preview(name: str) -> None:
        if path := os.environ.get("PROMPTS_WEB_PREVIEW"):
            page.screenshot(
                path=Path(path) / f"{name}-{width}.png", animations="disabled"
            )

    page.set_default_timeout(5000)
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    page.goto("https://prompts.invalid/prompts")
    expect(page.get_by_role("heading", name="提示词工程")).to_be_visible()
    expect(
        page.get_by_text("AI 模板、审阅草稿、版本与编译预览", exact=True)
    ).to_be_visible()
    editor = page.get_by_role("textbox", name="模板正文")
    expect(editor).to_have_value(original["body"])
    settings = page.get_by_role("button", name="模型设置", exact=True)
    settings.click()
    sheet = page.get_by_role("dialog", name="模型设置")
    stats = sheet.get_by_role("region", name="模型调用统计")
    expect(stats.get_by_text("¥18.64")).to_be_visible()
    expect(stats.get_by_text("¥0.00")).to_be_visible()
    assert stats.locator("dd").all_text_contents() == ["¥0.87", "¥17.78"]
    assert stats.evaluate("""el => [...el.querySelectorAll('dd')].every(
        amount => amount.clientHeight <= parseFloat(getComputedStyle(amount).lineHeight)
    )""")
    sheet_body = sheet.locator('[data-dialog-section="body"]')
    assert sheet_body.evaluate("el => el.scrollWidth <= el.clientWidth")
    preview("settings")
    close_by_overlay(page, sheet, settings, width)
    settings.click()
    save = sheet.get_by_role("button", name="保存设置")
    expect(save).to_be_disabled()
    thinking = sheet.get_by_label("深度思考")
    thinking.select_option("true")
    expect(save).to_be_enabled()
    expect(sheet.get_by_text("未保存修改")).to_be_visible()
    thinking.select_option("false")
    expect(save).to_be_disabled()
    sheet.get_by_label("Pro 输出").focus()
    expect(save).to_be_in_viewport()
    page.keyboard.press("Escape")
    expect(settings).to_be_focused()
    page.get_by_role("button", name="使用记录").click()
    page.get_by_role("link", name=re.compile("^正式使用")).click()
    expect(page.get_by_text("此版本暂无正式使用记录")).to_be_visible()
    bar = page.get_by_role("region", name="提示词使用记录")
    expect(bar.get_by_text("逐字稿校对 · V1")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    bar.get_by_role("button", name="正式使用").press("ArrowRight")
    expect(page.get_by_text("此版本暂无评测任务")).to_be_visible()
    bar.get_by_role("link", name="返回提示词工程").click()
    expect(editor).to_have_value(original["body"])
    directory = page.get_by_role(
        "heading" if width >= 1024 else "button", name="模板目录", exact=True
    )
    title = page.get_by_role("heading", name=template["name"], exact=True)
    for heading in (directory, title):
        expect(heading.locator('svg.text-accent[aria-hidden="true"]')).to_be_visible()
    if width >= 1280:
        expect(page.get_by_role("button", name="保存草稿")).to_be_in_viewport(ratio=1)
        expect(page.get_by_role("button", name="收起目录")).to_have_count(0)
        expect(page.get_by_role("button", name="展开目录")).to_have_count(0)
        expect(page.get_by_role("textbox", name="搜索提示词")).to_be_visible()
    # 拉长正文后检查顶部页签仍保持吸顶。
    bounds = page.locator(".prompt-source").evaluate("""async el => {
      const ws = document.querySelector('#app-workspace');
      const section = el.closest('section');
      const toolbar = section.querySelector('.prompt-toolbar');
      const tools = section.querySelector('.prompt-tools');
      const directory = document.querySelector('aside[aria-label="模板目录"]');
      const initial = el.style.height;
      el.style.height = '180vh';
      // 减少动效仍有极短的尺寸过渡，待测试高度生效后再滚动。
      await Promise.all(el.getAnimations().map(animation => animation.finished));
      ws.scrollTop += section.getBoundingClientRect().top - ws.getBoundingClientRect().top + 160;
      const result = [toolbar.getBoundingClientRect().top - ws.getBoundingClientRect().top,
        tools.getBoundingClientRect().top - toolbar.getBoundingClientRect().bottom,
        directory.getBoundingClientRect().top - ws.getBoundingClientRect().top];
      el.style.height = initial;
      await Promise.all(el.getAnimations().map(animation => animation.finished));
      ws.scrollTop = 0;
      return result;
    }""")
    assert abs(bounds[0]) < 1, bounds
    assert abs(bounds[1]) < 1, bounds
    if width >= 1024:
        assert abs(bounds[2] - 16) < 1, bounds

    # 软换行后文本框和行号层必须同高并保持同步。
    def check_alignment() -> None:
        sizes = editor.evaluate("""el => {
          const mirror = el.previousElementSibling;
          return [el.scrollHeight, mirror.scrollHeight, el.scrollTop, mirror.scrollTop];
        }""")
        assert abs(sizes[0] - sizes[1]) <= 1, sizes
        assert abs(sizes[2] - sizes[3]) <= 1, sizes

    check_alignment()
    page.get_by_role("button", name="行号", exact=True).click()
    check_alignment()
    page.get_by_role("button", name="行号", exact=True).click()
    page.get_by_role("button", name="Markdown 高亮").click()
    expect(editor).to_have_value(original["body"])
    page.get_by_role("button", name="Markdown 高亮").click()
    editor.evaluate("el => el.setSelectionRange(2, 8)")
    page.get_by_role("button", name="放大正文").click()
    expect(page.get_by_role("dialog", name=template["name"])).to_be_visible()
    expect(editor).to_be_focused()
    assert (
        editor.evaluate("el => el.value.slice(el.selectionStart, el.selectionEnd)")
        == "PT-025"
    )
    editor.press("Meta+f")
    keyword = page.get_by_role("textbox", name="查找内容")
    expect(keyword).to_have_value("PT-025")
    keyword.fill("实时财经逐字稿")
    expect(page.locator(".prompt-mirror mark")).to_have_text("实时财经逐字稿")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    keyword.press("Escape")
    expect(keyword).to_be_hidden()
    expect(editor).to_be_focused()
    editor.fill("放大窗口中的未保存修改")
    expect(page.get_by_role("textbox", name="修改说明")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_be_hidden()
    expect(editor).to_have_value("放大窗口中的未保存修改")
    long_text = (
        "# 起点\n"
        + ("中文测试 `payload.value` **约束** " * 8 + "\n\n") * 160
        + "末尾定位"
    )
    editor.fill(long_text)
    if width == 1440:
        check_editor_return(page, long_text, width, height)
    editor.press("Control+f")
    keyword.fill("末尾定位")
    hit = page.locator(".prompt-mirror mark")
    expect(hit).to_be_in_viewport()
    limits = hit.evaluate("""mark => {
      const hit = mark.getBoundingClientRect();
      return [hit.top - document.querySelector('.prompt-tools').getBoundingClientRect().bottom,
        document.querySelector('#app-workspace').getBoundingClientRect().bottom - hit.bottom];
    }""")
    assert min(limits) >= -1, limits
    check_alignment()
    page.get_by_role("textbox", name="替换内容").fill("已修改")
    page.get_by_role("button", name="替换", exact=True).click()
    expect(editor).to_have_value(long_text.replace("末尾定位", "已修改"))
    page.get_by_role("button", name="撤销替换").click()
    expect(editor).to_have_value(long_text)
    page.get_by_role("button", name="关闭查找").click()
    editor.fill(original["body"])
    expect(page.get_by_text("未保存修改")).to_be_hidden()
    search = page.get_by_role("textbox", name="搜索提示词")
    if width < 1024:
        expect(search).to_be_hidden()
        page.get_by_role("button", name="模板目录").click()
    page.get_by_role("button", name="使用帮助").click()
    expect(page.get_by_role("dialog", name="提示词工程使用帮助")).to_be_visible()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="模型与变量").click()
    expect(page.get_by_role("dialog", name="模型与变量")).to_be_visible()
    preview("model")
    expect(page.get_by_text(original["schema_ref"])).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("button", name="受控试用")).to_have_count(0)
    search.fill("pt-025")
    entry = page.get_by_role("button", name=template["name"], exact=True)
    expect(entry).to_have_text(template["name"])
    expect(entry).to_have_attribute("title", f"{template['name']}（PT-025）")
    expect(page.get_by_role("heading", name=template["name"])).to_have_attribute(
        "title", "PT-025"
    )
    page.get_by_role("button", name="清空搜索").click()
    expect(search).to_have_value("")
    expect(entry).to_be_visible()
    search.fill("不存在")
    expect(page.get_by_text("未找到匹配模板")).to_be_visible()
    page.get_by_role("button", name="清空搜索条件").click()
    expect(search).to_have_value("")
    expect(entry).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # 保留三处分散修改，验证窄屏、换行、方向、首尾跳转和未保存内容。
    paragraphs = original["body"].split("\n\n")
    paragraphs[1] += " 不纠正事实。"
    paragraphs[len(paragraphs) // 2] += " 证据不足时标记疑点。"
    paragraphs[-1] = "以下仅为示例。\n" + paragraphs[-1]
    changed = "\n\n".join(paragraphs)
    editor.fill(changed)
    page.get_by_role("button", name="版本对比").click()
    region = page.get_by_role("region", name="正文差异")
    expect(region).to_be_visible()
    expect(page.get_by_text("未保存修改", exact=True).last).to_be_visible()
    expect(page.get_by_text("1 / 3 处", exact=True)).to_be_visible()
    baseline = page.get_by_role("combobox", name="对比基准")
    current = page.get_by_role("combobox", name="当前对比版本")
    expect(current).to_have_count(0)
    left = page.get_by_role("button", name="复制基准正文").bounding_box()
    right = page.get_by_role("button", name="复制当前正文").bounding_box()
    assert left
    assert right
    assert abs(left["y"] - right["y"]) < 1
    assert left["x"] < right["x"]
    assert right["x"] + right["width"] <= width
    split = page.get_by_role("button", name="双栏", exact=True)
    unified = page.get_by_role("button", name="统一", exact=True)
    if width >= 1440:
        expect(split).to_have_attribute("aria-pressed", "true")
    if width < 600:
        expect(unified).to_have_attribute("aria-pressed", "true")
    split.click()
    first = region.locator('[data-change="1"]')
    assert first.evaluate("""el => {
      const a = el.firstElementChild.children[0].getBoundingClientRect();
      const b = el.firstElementChild.children[1].getBoundingClientRect();
      return Math.abs(a.top - b.top) < 1 && a.right <= b.left + 1;
    }""")
    assert region.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="下一处变更").click()
    expect(region.locator('[data-change="2"]')).to_have_attribute(
        "aria-current", "true"
    )
    unified.click()
    page.get_by_label("只看变更").uncheck()
    page.get_by_role("button", name="放大对比").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("2 / 3 处")).to_be_visible()
    dialog.get_by_role("button", name="双栏").click()
    page.keyboard.press("F7")
    expect(dialog.get_by_text("3 / 3 处")).to_be_visible()
    expect(region.locator('[data-change="3"]')).to_be_in_viewport()
    dialog.get_by_label("跳到变更").select_option("1")
    page.keyboard.press("Shift+F7")
    expect(dialog.get_by_text("3 / 3 处")).to_be_visible()
    assert region.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("3 / 3 处", exact=True)).to_be_visible()
    page.get_by_label("只看变更").check()
    page.get_by_role("button", name="提示词正文").click()
    expect(editor).to_have_value(changed)
    editor.fill("浏览器测试提示词")
    page.get_by_role("button", name="专注模式").click()
    expect(search).to_be_hidden()
    expect(editor).to_have_value("浏览器测试提示词")
    page.get_by_role("button", name="退出专注").click()
    expect(search).to_be_visible()
    editor.press("Control+s")
    expect(page.get_by_text("草稿已保存，等待样本评测。")).to_be_visible()
    page.get_by_role("button", name="专注模式").click()
    switch = page.get_by_role("button", name=re.compile("^打开版本历史"))
    discard = page.get_by_role("button", name="丢弃草稿", exact=True)
    expect(discard).to_be_enabled()
    switch.click()
    close_by_overlay(page, page.get_by_role("dialog", name="版本历史"), switch, width)
    switch.click()
    page.get_by_role("button", name="已发布 V1").click()
    expect(editor).to_have_value(original["body"])
    expect(discard).to_have_count(0)
    switch.click()
    page.get_by_role("button", name="草稿 V2").click()
    expect(editor).to_have_value("浏览器测试提示词")
    page.get_by_role("button", name="退出专注").click()
    page.get_by_role("button", name="版本对比").click()
    expect(page.locator("ins")).to_have_text("浏览器测试提示词")
    expect(page.locator("del").first).to_be_visible()
    baseline.select_option(DRAFT)
    expect(page.get_by_text("两个版本的正文相同", exact=False)).to_be_visible()
    current.select_option(VERSION)
    expect(page.get_by_text("基准 V2", exact=True)).to_be_visible()
    expect(page.get_by_text("当前 V1", exact=True)).to_be_visible()
    current.select_option(DRAFT)
    page.get_by_role("button", name="与发布版对比").click()
    expect(page.get_by_text("当前 V2", exact=True)).to_be_visible()
    expect(baseline).to_have_value(VERSION)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="编译预览").click()
    sample = page.get_by_role("textbox", name="样本 JSON")
    sample.fill("[")
    expect(page.get_by_role("button", name="编译检查")).to_be_disabled()
    sample.fill('{"segments": []}')
    page.get_by_role("button", name="补齐缺失字段").click()
    assert json.loads(sample.input_value()) == {"segments": [], "context": None}
    page.get_by_role("button", name="编译检查").click()
    expect(page.get_by_text("编译预览已生成")).to_be_visible()
    expect(page.get_by_role("button", name="评测与发布")).to_have_count(0)
    new_eval = page.get_by_role("button", name="新建评测")
    save_draft = page.get_by_role("button", name="保存草稿")
    expect(new_eval).to_be_enabled()
    assert new_eval.bounding_box()["x"] > save_draft.bounding_box()["x"]
    assert new_eval.evaluate(
        "el => el.previousElementSibling?.getAttribute('aria-label') === '保存草稿'"
    )
    switch.click()
    page.get_by_role("button", name="已发布 V1").click()
    expect(page.get_by_role("button", name="新建评测")).to_be_disabled()
    expect(page.get_by_text("当前发布基线 V1", exact=True)).to_have_count(0)
    preview("published")
    page.get_by_role("button", name="评测历史").click()
    expect(page.get_by_text("暂无评测记录")).to_be_visible()
    switch.click()
    page.get_by_role("button", name="草稿 V2").click()
    page.get_by_role("button", name="新建评测").click()
    dialog = page.get_by_role("dialog", name="新建 A/B 评测")
    history = dialog.get_by_label("历史运行", exact=True)
    sample_id = "00000000-0000-4000-8000-000000000325"
    history.select_option("00000000-0000-4000-8000-000000000326")
    dialog.get_by_role("spinbutton", name="本次费用上限").fill("0.2")
    history.select_option(sample_id)
    expect(dialog.get_by_role("spinbutton", name="本次费用上限")).to_have_value("")
    dialog.get_by_role("button", name="下一页").click()
    expect(history).to_have_value(sample_id)
    assert history.evaluate(
        "el => el.getBoundingClientRect().right <= "
        "el.parentElement.parentElement.getBoundingClientRect().right"
    )
    cost = dialog.get_by_role("spinbutton", name="本次费用上限")
    cost.fill("0.2")
    dialog.get_by_label("本次 A/B 共用模型").select_option("pro")
    expect(cost).to_have_value("")
    dialog.get_by_label("本次 A/B 共用模型").select_option("flash")
    cost.fill("0.2")
    dialog.get_by_role("button", name="真实模型").press("ArrowRight")
    expect(dialog.get_by_role("button", name="离线回放")).to_be_focused()
    expect(dialog.get_by_label("历史输入版本 ID")).to_be_visible()
    expect(cost).to_have_count(0)
    body = dialog.locator('[data-dialog-section="body"]')
    assert body.evaluate("el => el.scrollWidth <= el.clientWidth")
    preview("replay")
    candidate = dialog.get_by_label("B 候选输出 JSON")
    candidate.focus()
    expect(candidate).to_be_in_viewport()
    expect(dialog.get_by_role("button", name="开始离线 A/B 校验")).to_be_in_viewport()
    dialog.get_by_role("button", name="真实模型").click()
    expect(cost).to_have_value("")
    cost.fill("0")
    expect(cost).to_have_attribute("aria-invalid", "true")
    expect(dialog.get_by_role("alert")).to_contain_text("请输入大于 0 的费用上限")
    expect(
        dialog.get_by_role("button", name="授权并开始真实 A/B 测试")
    ).to_be_disabled()
    cost.fill("0.1")
    expect(dialog.get_by_role("alert")).to_have_count(0)
    assert body.evaluate("el => el.scrollWidth <= el.clientWidth")
    preview("provider")
    page.get_by_role("button", name="授权并开始真实 A/B 测试").click()
    expect(page.get_by_role("button", name="确认发布")).to_be_enabled()
    expect(page.get_by_role("button", name="评测历史")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.get_by_text("发布证据已齐备，共 1 条有效记录")).to_be_visible()
    expect(page.get_by_text("随发布提交", exact=True)).to_be_visible()
    expect(page.get_by_text("发布基线 A")).to_have_count(0)
    expect(page.get_by_text("候选版本 B")).to_have_count(0)
    evidence_row = page.locator("#review-00000000-0000-4000-8000-000000000425")
    expect(evidence_row).to_have_attribute("aria-current", "true")
    expect(evidence_row).to_contain_text("V1 → V2")
    expect(evidence_row).to_contain_text("真实模型")
    expect(evidence_row.get_by_role("link")).to_have_attribute(
        "href",
        "/tasks/00000000-0000-4000-8000-000000000425?from=review-directory"
        f"&reviewTemplate={TEMPLATE}&reviewVersion={DRAFT}"
        "&reviewTask=00000000-0000-4000-8000-000000000425",
    )
    preview("results")
    dims = page.evaluate("() => [innerWidth, document.documentElement.scrollWidth]")
    assert dims[1] <= dims[0], dims
    page.get_by_role("button", name="提示词正文").click()
    expect(discard).to_be_enabled()
    discard.click()
    expect(page.get_by_role("dialog", name="丢弃草稿 V2？")).to_be_visible()
    page.get_by_role("button", name="取消", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(editor).to_have_value("浏览器测试提示词")
    editor.fill("暂存的本地修改")
    expect(discard).to_be_disabled()
    switch.click()
    page.get_by_role("button", name="已发布 V1").click()
    page.get_by_role("button", name="继续编辑").click()
    expect(editor).to_have_value("暂存的本地修改")
    editor.fill("浏览器测试提示词")
    expect(page.get_by_role("button", name="执行日志")).to_have_count(0)
    if width < 1024 and search.is_visible():
        page.get_by_role("button", name="模板目录", exact=True).click()
        expect(search).to_be_hidden()
    expect(discard).to_be_in_viewport(ratio=1)
    assert page.locator(".prompt-toolbar").evaluate(
        "el => el.scrollWidth <= el.clientWidth"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name=re.compile("^打开版本历史")).click()
    discard_row = page.get_by_role("button", name="丢弃 V2 草稿", exact=True)
    expect(discard_row).to_be_visible()
    preview("history")
    if width == 820:
        discard_row.click()
    else:
        page.keyboard.press("Escape")
        expect(discard).to_be_visible()
        discard.click()
    expect(page.get_by_role("dialog", name="丢弃草稿 V2？")).to_be_visible()
    page.get_by_role("button", name="确认丢弃").click()
    if width == 820:
        expect(page.get_by_role("dialog", name="版本历史")).to_be_visible()
    else:
        expect(switch).to_have_accessible_name("打开版本历史，当前为已发布 V1")
        switch.click()
    expect(page.get_by_role("button", name="草稿 V2")).to_have_count(0)
    page.get_by_role("button", name="已丢弃", exact=True).click()
    page.get_by_text("已丢弃 V2").click()
    expect(page.get_by_text("浏览器测试提示词", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="提示词正文").click()
    expect(editor).to_have_value(original["body"])
    if width in (1440, 390):
        # V2 已丢弃，另有 19 份草稿与已发布 V1，刚好两页。
        versions[:0] = [
            {
                **original,
                "id": f"00000000-0000-4000-8000-{revision:012d}",
                "revision": revision,
                "state": "draft",
                "body": f"合成提示词 V{revision}",
                "change_reason": "合成样本，检查跨页丢弃后当前版本和阅读位置保持一致。"
                * 3,
                "etag": f"fixture-draft-{revision}",
            }
            for revision in range(21, 2, -1)
        ]
        check_continuous_discard(page)
        expect(editor).to_have_value(str(original["body"]))
        print(f"{width}×{height} 第二页连续丢弃、滚动位置、选中状态与确认提示通过")
    switch.click()
    page.get_by_role("button", name="已发布 V1").click()
    editor.fill("未保存文本")
    page.get_by_role("button", name="放弃修改", exact=True).click()
    page.get_by_role("button", name="继续编辑").click()
    expect(editor).to_have_value("未保存文本")
    if width < 768:
        page.get_by_title("查看已打开的标签").click()
    page.get_by_role("button", name="关闭 提示词工程").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    page.get_by_role("button", name="取消关闭").click()
    expect(editor).to_have_value("未保存文本")
    dims = page.evaluate("() => [innerWidth, document.documentElement.scrollWidth]")
    assert dims[1] <= dims[0], dims
    assert not errors, errors
    print(
        f"{width}×{height} 两栏布局、抽屉、草稿丢弃、无旧日志入口、"
        "编辑、对比、编译、A/B 和标签关闭保护通过"
    )
    context.close()


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for size in ((1440, 900), (1280, 800), (820, 1024), (390, 844), (320, 700)):
                verify(browser, *size)
        finally:
            browser.close()
