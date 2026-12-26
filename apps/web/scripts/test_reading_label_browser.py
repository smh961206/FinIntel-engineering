"""本机打开合成 PT-026 标注页，验证 Unicode 断点、盲标交互与下载内容。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from browser_preflight import require_local_browser
from playwright.sync_api import Browser, Locator, Route, expect, sync_playwright

TEMPLATE = Path(__file__).resolve().parents[3] / "evals/ai/pt-026-label.html"
TOKEN = "__FININTEL_WINDOWS__"
CONTEXT = "</script><img src=x onerror=alert(1)>这是邻文"


def point(ref: str, *, required: bool = False) -> dict[str, object]:
    return {
        "boundary_ref": ref,
        "kind": "terminal",
        "required": required,
        "before": "",
        "after": "",
    }


def sample(path: Path, *, invalid: bool = False) -> str:
    windows = [
        {
            "id": "sample-a",
            "segments": [
                {"sequence_no": 3, "text": CONTEXT, "target": False},
                {"sequence_no": 4, "text": "甲😀。乙？丙。丁！", "target": True},
                {"sequence_no": 5, "text": "后文", "target": False},
            ],
            # 刻意与正文次序不同，下载时仍须按输入候选顺序排列。
            "candidates": [
                point("s4:7"),
                point("s4:999" if invalid else "s4:3"),
                point("s4:5"),
                point("s4:9", required=True),
            ],
        },
        {
            "id": "sample-b",
            "segments": [{"sequence_no": 10, "text": "好。", "target": True}],
            "candidates": [point("s10:2")],
        },
    ]
    template = TEMPLATE.read_text(encoding="utf-8")
    assert template.count(TOKEN) == 1
    payload = json.dumps(windows, ensure_ascii=False).replace("<", "\\u003c")
    path.write_text(template.replace(TOKEN, payload), encoding="utf-8")
    return path.as_uri()


def verify(browser: Browser, width: int, height: int, valid: str, invalid: str) -> None:
    page = browser.new_page(
        viewport={"width": width, "height": height},
        service_workers="block",
        accept_downloads=True,
        has_touch=width < 600,
    )
    errors: list[str] = []

    def isolate(route: Route) -> None:
        if route.request.url in (valid, invalid) or route.request.url.startswith("blob:"):
            route.continue_()
        else:
            errors.append("意外请求")
            route.abort()

    def radio(index: int, label: str) -> Locator:
        group = page.get_by_role("radiogroup", name=f"断点 {index}", exact=True)
        return group.get_by_role("radio", name=label, exact=True)

    page.route("**/*", isolate)
    page.on("pageerror", lambda error: errors.append(type(error).__name__))
    page.goto(valid)
    download = page.get_by_role("button", name="下载标注 JSON")
    expect(download).to_be_disabled()
    expect(page.get_by_text(CONTEXT, exact=True)).to_be_visible()
    expect(page.locator("img")).to_have_count(0)
    expect(page.get_by_role("radiogroup")).to_have_count(3)
    expect(page.get_by_text("段末 · 已锁定", exact=True)).to_be_visible()
    first = page.get_by_role("radiogroup", name="断点 2", exact=True)
    assert first.evaluate("node => node.previousSibling.textContent") == "甲😀。"
    assert page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth &&
        [...document.querySelectorAll('.copy, nav')].every(
          el => el.scrollWidth <= el.clientWidth + 1)""")
    radio(2, "连读").check()
    radio(3, "句末").check()
    page.get_by_role("button", name="下一窗").click()
    expect(page.get_by_text("已标 2 / 4")).to_be_visible()
    radio(1, "段末").check()
    expect(download).to_be_disabled()
    page.get_by_role("button", name="定位未标断点").click()
    expect(radio(1, "连读")).to_be_focused()
    expect(radio(2, "连读")).to_be_checked()
    expect(radio(3, "句末")).to_be_checked()
    radio(1, "段末").check()
    expect(download).to_be_enabled()
    with page.expect_download() as pending:
        download.click()
    result = json.loads(pending.value.path().read_text(encoding="utf-8"))
    assert result["format"] == "pt-026-blind.v1"
    assert result["windows"] == {
        "sample-a": {
            "sentence_end_refs": ["s4:7", "s4:5", "s4:9"],
            "paragraph_end_refs": ["s4:7", "s4:9"],
        },
        "sample-b": {"sentence_end_refs": ["s10:2"], "paragraph_end_refs": ["s10:2"]},
    }
    page.goto(invalid)
    expect(page.get_by_role("alert")).to_contain_text("无法读取样本")
    expect(download).to_be_disabled()
    assert not errors, errors
    page.close()
    print(f"{width}×{height} 合成盲标、导航、窄屏、导出和异常输入通过")


if __name__ == "__main__":
    require_local_browser()
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        root = Path(folder).resolve()
        valid = sample(root / "valid.html")
        invalid = sample(root / "invalid.html", invalid=True)
        browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True, headless=True)
        try:
            for size in ((1280, 820), (390, 844), (320, 640)):
                verify(browser, *size, valid, invalid)
        finally:
            browser.close()
