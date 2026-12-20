"""使用离线构建及合成接口验证提示词工作区的桌面、手机布局。"""

import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
TEMPLATE = "00000000-0000-4000-8000-000000000025"
VERSION = "00000000-0000-4000-8000-000000000125"
DRAFT = "00000000-0000-4000-8000-000000000225"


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
        "name": "实时财经逐字稿候选校对",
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
    }
    draft: dict[str, object] | None = None
    responses = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/live-monitors": {"items": []},
        f"/api/v1/prompt-versions/{VERSION}": original,
    }
    bundle = WEB / "dist"
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        is_mobile=width < 700,
        has_touch=width < 700,
    )
    errors: list[str] = []

    def intercept(route: Route) -> None:
        nonlocal draft
        url = urlsplit(route.request.url)
        if url.netloc != "prompts.invalid":
            route.abort()
        elif url.path == "/prompts":
            route.fulfill(path=bundle / "index.html")
        elif url.path.startswith("/assets/") and (bundle / url.path[1:]).resolve().is_relative_to(
            bundle
        ):
            route.fulfill(path=bundle / url.path[1:])
        elif url.path == "/api/v1/prompts":
            route.fulfill(
                json={"items": [{**template, "revision": 2 if draft else 1}], "next_cursor": None}
            )
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/versions":
            if route.request.method == "POST":
                body = route.request.post_data_json
                assert body["base_version_id"] == VERSION
                assert body["change_reason"] == "浏览器验证"
                draft = {
                    **original,
                    "id": DRAFT,
                    "revision": 2,
                    "state": "draft",
                    "body": body["body"],
                    "change_reason": body["change_reason"],
                }
                route.fulfill(json=draft)
            else:
                route.fulfill(
                    json={"items": [draft, original] if draft else [original], "next_cursor": None}
                )
        elif url.path == f"/api/v1/prompt-versions/{DRAFT}" and draft:
            route.fulfill(json=draft)
        elif url.path == f"/api/v1/prompts/{TEMPLATE}/preview":
            assert route.request.post_data_json["version_id"] == DRAFT
            route.fulfill(
                json={
                    "system_message": "编译预览已生成",
                    "data_message": "示例样本",
                    "schema_hash": "fixture",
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
    page.goto("https://prompts.invalid/prompts")
    expect(page.get_by_role("heading", name="提示词工程")).to_be_visible()
    editor = page.get_by_role("textbox", name="模板正文")
    expect(editor).to_have_value(original["body"])
    editor.fill("浏览器测试提示词")
    page.get_by_role("textbox", name="修改说明").fill("浏览器验证")
    page.get_by_role("button", name="保存草稿").click()
    expect(page.get_by_text("草稿已保存，等待样本评测。")).to_be_visible()
    page.get_by_role("button", name="版本对比").click()
    expect(page.get_by_text("浏览器测试提示词", exact=True)).to_be_visible()
    page.get_by_role("button", name="编译预览").click()
    page.get_by_role("button", name="编译检查").click()
    expect(page.get_by_text("编译预览已生成")).to_be_visible()
    page.get_by_role("button", name="提示词正文").click()
    editor.fill("未保存文本")
    page.get_by_role("button", name="关闭 提示词工程").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    page.get_by_role("button", name="取消关闭").click()
    expect(editor).to_have_value("未保存文本")
    dims = page.evaluate("() => [innerWidth, document.documentElement.scrollWidth]")
    assert dims[1] <= dims[0], dims
    assert not errors, errors
    print(f"{width}×{height} 提示词编辑、草稿、编译、标签关闭保护及布局通过")
    context.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True, headless=True)
        try:
            for size in ((1440, 900), (390, 844)):
                verify(browser, *size)
        finally:
            browser.close()
