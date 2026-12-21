"""仅使用静态包和合成接口检查任务详情及跳转，禁止外网请求。"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from test_tasks_browser import bundle, fixtures, task


def verify(browser, width, height):
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        reduced_motion="reduce",
        is_mobile=width < 700,
        has_touch=width < 700,
    )
    item = task(2)
    task_path = "/tasks/" + item["id"]
    endpoint = "/api/v1" + task_path
    version = "9faa5555-0000-4000-8000-000000000456"
    item.update(
        attempt_no=1,
        result_version_ids=[version],
        cancel_allowed=False,
        delete_blocker=None,
    )
    meta = item["context"]
    text = (
        "回看上午的分时图，上证指数在开盘后的半个小时里波动比较大，成交量也明显放大。"
    )
    meta.update(
        playback_start_ms=1651779,
        result_detail={
            "version_id": version,
            "text": text,
            "source_text": text.replace("上证指数", "上正指数").replace(
                "成交量", "成交亮"
            ),
            "edits": [
                {
                    "original": "上正指数",
                    "replacement": "上证指数",
                    "reason": "指数名称校对",
                },
                {
                    "original": "成交亮",
                    "replacement": "成交量",
                    "reason": "财经术语校对",
                },
            ],
        },
    )
    live = meta["live_session_id"]
    contents = "/api/v1/contents/" + item["content_id"]
    session = "/api/v1/live-sessions/" + live
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {"items": [], "accounts": [], "next_cursor": None},
        "/api/v1/live-monitors": {"items": []},
        endpoint: item,
        endpoint + "/attempts": {
            "items": [
                {
                    "id": "33110987-0000-4000-8000-000000000654",
                    "state": "SUCCEEDED",
                    "attempt_no": 1,
                    "started_at": "2026-12-13T23:59:50Z",
                    "ended_at": item["updated_at"],
                    "duration_ms": 10000,
                    "error_code": None,
                }
            ],
            "next_cursor": None,
        },
        session: {
            "id": live,
            "creator_id": version,
            "content_id": item["content_id"],
            "platform": "douyin",
            "session_state": "CLOSED",
            "recording_state": "STOPPED",
            "platform_state": "OFFLINE",
            "ai_state": "SUCCESS",
            "recorded_ms": 1700000,
            "lag_ms": None,
            "revision": 1,
            "detected_at": item["updated_at"],
            "started_at": item["updated_at"],
            "ended_at": "2026-12-14T00:30:00Z",
        },
        session + "/playback": {
            "session_id": live,
            "items": [
                {
                    "kind": "GAP",
                    "segment_id": None,
                    "start_ms": 0,
                    "end_ms": 1700000,
                    "gap_cause": "DISCONNECT",
                }
            ],
        },
        contents + "/transcript": {"items": [], "next_cursor": None},
    }
    errors = []

    def intercept(route):
        url = urlsplit(route.request.url)
        path = url.path
        if url.netloc != "tasks.invalid" or route.request.method != "GET":
            errors.append(path)
            route.abort()
        elif path == task_path:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path in api:
            route.fulfill(json=api[path])
        elif path in (
            "/api/v1/stream",
            contents + "/timeline",
            contents + "/live-summary",
            "/favicon.ico",
            "/favicon.svg",
        ):
            route.fulfill(status=204)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    page.goto("https://tasks.invalid" + task_path)
    panel = page.get_by_test_id("task-detail-page")
    expect(panel.get_by_text("10 秒", exact=True)).to_be_visible()
    expect(panel.get_by_text("live_segment.correct", exact=True)).not_to_be_visible()
    expect(panel.get_by_role("button", name="删除任务记录")).to_have_count(0)
    panel.get_by_role("button", name="更多操作").click()
    expect(panel.get_by_role("button", name="删除任务记录")).to_be_visible()
    panel.get_by_role("button", name="更多操作").click()
    expect(panel.locator("header")).to_contain_text("抖音 · 海风财经")
    expect(panel.get_by_text("第 1 次尝试")).to_have_count(0)
    expect(panel.locator('p[aria-label="校对后逐字稿"]')).to_be_in_viewport(ratio=1)
    for name in ("校对后", "原文", "差异对比"):
        tab = panel.get_by_role("button", name=name, exact=True)
        expect(tab.locator('svg[aria-hidden="true"]')).to_be_visible()
    panel.get_by_role("button", name="差异对比").click()
    expect(panel.locator('p[aria-label="差异对比"] del')).to_have_count(2)

    def check():
        assert panel.evaluate(
            """el => [el, ...el.querySelectorAll('section, details[open]')].every(x => x.scrollWidth <= x.clientWidth + 1)"""
        ), width

    check()
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-detail-{width}.png")
    technical = panel.get_by_text("技术详情", exact=True)
    expect(technical.locator('svg[aria-hidden="true"]')).to_be_visible()
    technical.click()
    panel.get_by_text("结果版本（1 个）", exact=True).click()
    panel.get_by_text("执行记录", exact=True).click()
    expect(panel.get_by_text("执行 ID", exact=True)).to_be_visible()
    expect(panel.get_by_text("live_segment.correct", exact=True)).to_be_visible()
    check()
    panel.get_by_role("link", name="定位分片").click()
    expect(
        page.get_by_text("任务分片起点 00:27:31.779 暂无可用录像，未定位。")
    ).to_be_visible()
    if width in (1440, 320):
        item.update(
            state="FAILED",
            progress=None,
            reason="音频分片不可用",
            missing_inputs=["分片 #56"],
            result_version_ids=[],
        )
        meta.update(result_detail=None, result_preview=None, result_summary=None)
        attempt = api[endpoint + "/attempts"]["items"][0]
        attempt.update(state="FAILED", error_code="MEDIA_MISSING")
        page.goto("https://tasks.invalid" + task_path)
        failure = panel.get_by_role("alert")
        expect(failure).to_contain_text("MEDIA_MISSING")
        expect(failure).to_be_in_viewport(ratio=1)
        expect(panel.get_by_role("region", name="实际处理结果")).to_have_count(0)
        check()
        if len(sys.argv) > 1:
            page.screenshot(path=Path(sys.argv[1]) / f"task-failure-{width}.png")
        item.update(
            state="RUNNING",
            progress=0.42,
            reason=None,
            missing_inputs=[],
            cancel_allowed=True,
        )
        attempt.update(state="RUNNING", error_code=None, ended_at=None, duration_ms=None)
        page.reload()
        expect(panel.get_by_role("progressbar")).to_be_in_viewport(ratio=1)
        expect(panel.get_by_text("42%", exact=True)).to_be_visible()
        assert panel.locator("h1").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        expect(panel.get_by_role("region", name="实际处理结果")).to_have_count(0)
        check()
        if len(sys.argv) > 1:
            page.screenshot(path=Path(sys.argv[1]) / f"task-running-{width}.png")
    assert not errors, errors
    print(f"{width}×{height} 任务详情首屏、差异、折叠及缺口提示通过")
    context.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in [
                (1440, 900),
                (1280, 800),
                (1024, 768),
                (768, 1024),
                (390, 844),
                (320, 640),
            ]:
                verify(browser, width, height)
        finally:
            browser.close()
