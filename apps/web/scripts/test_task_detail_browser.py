"""仅使用静态包和合成接口检查任务详情及跳转，禁止外网请求。"""

import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import expect, sync_playwright
from test_tasks_browser import bundle, fixtures, task


def check_zoom(page, width):
    """仅在独立临时 Chrome 配置中改变原生缩放，验证分栏折回单栏时的焦点。"""
    settings = page.context.new_page()
    settings.goto("chrome://settings/appearance")
    zoom = settings.locator("#zoomLevel")
    workspace = page.locator("#app-workspace")
    for factor in (2, 1.25, 1):
        zoom.select_option(value=str(factor))
        page.bring_to_front()
        page.wait_for_function(
            "([w,d]) => innerWidth === w && devicePixelRatio === d",
            arg=[width / factor, factor],
            timeout=5000,
        )
        expect(page.get_by_role("region", name="对照视图")).to_have_count(0)
        expect(workspace.get_by_text("差异 1 / 2")).to_be_visible()
        expect(workspace).to_be_focused()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert workspace.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    settings.close()
    print("Chrome 原生缩放 100% → 200% → 125% → 100%，保留差异、焦点和单栏")


def verify(context, width, height, *, native_zoom=False):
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
        sequence=56,
        playback_start_ms=1651779,
        result_detail={
            "version_id": version,
            "text": text,
            "correction_versions": {
                "source_id": "6f88de2d-7870-4e02-8908-32a8aa306ea4",
                "source_revision": 3,
                "result_revision": 2,
                "result_status": "human",
            },
            "source_text": text.replace("上证指数", "上正指数").replace(
                "成交量", "成交亮"
            ),
            "edits": [
                {
                    "start": text.index("上证指数"),
                    "end": text.index("上证指数") + 4,
                    "original": "上正指数",
                    "replacement": "上证指数",
                    "reason": "指数名称校对",
                },
                {
                    "start": text.index("成交量"),
                    "end": text.index("成交量") + 3,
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
        session + "/bookmarks": {"revision": 0, "items": []},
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
        **CONFIG_STATUS_API,
    }
    errors = []
    trace_reads = []
    model = "fixture-model-" + "9" * 72
    trace = {
        "timeline": [
            {
                "point_id": "event-1",
                "state": "QUEUED",
                "recorded_at": "2026-12-20T00:00:00Z",
                "attempt_no": None,
                "duration_ms": 315,
            },
            {
                "point_id": "attempt-1",
                "state": "RUNNING",
                "recorded_at": "2026-12-20T00:00:00.315Z",
                "attempt_no": 1,
                "duration_ms": 1250,
            },
            {
                "point_id": "current",
                "state": "SUCCESS",
                "recorded_at": None,
                "attempt_no": None,
                "duration_ms": None,
            },
        ],
        "calls": [
            {
                "id": version,
                "run_id": live,
                "attempt_no": 1,
                "created_at": item["updated_at"],
                "provider": "fixture",
                "service": "chat",
                "tool": None,
                "model_id": model,
                "model_version": "model-v3",
                "input_tokens": 123,
                "output_tokens": 42,
                "pages": None,
                "audio_seconds": None,
                "state": "settled",
                "currency": "CNY",
                "estimated": False,
                "amount": "0.00000001",
            },
            {
                "id": live,
                "run_id": live,
                "attempt_no": 1,
                "created_at": item["updated_at"],
                "provider": "fixture",
                "service": "chat",
                "tool": None,
                "model_id": model,
                "model_version": None,
                "input_tokens": None,
                "output_tokens": None,
                "pages": None,
                "audio_seconds": None,
                "state": "unknown",
                "currency": "CNY",
                "estimated": False,
                "amount": None,
            },
            *[
                {
                    "id": f"0000000{index}-1111-4000-8000-000000000901",
                    "run_id": live,
                    "attempt_no": 1,
                    "created_at": item["updated_at"],
                    "provider": "fixture",
                    "service": "asr",
                    "tool": None,
                    "model_id": None,
                    "model_version": None,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "pages": 0,
                    "audio_seconds": "4.44",
                    "state": "settled",
                    "currency": "CNY",
                    "estimated": False,
                    "amount": "0.00000000",
                }
                for index in range(1, 5)
            ],
        ],
        "relations": [
            {
                "id": version,
                "relation": "upstream",
                "kind": "live_segment.asr",
                "state": "SUCCESS",
            }
        ],
        "versions": [
            {
                "id": f"00000000-0000-4000-8000-{index:012d}",
                "attempt_no": index,
                "created_at": item["updated_at"],
                "scene": "PT-025",
                "provider": "fixture",
                "model_id": model,
                "model_versions": ["model-v3"],
                "config_version": "fixture-v2",
                "runtime_revision": 2,
                "simulated": False,
                "prompts": [
                    {
                        "id": version,
                        "template_id": live,
                        "code": "PT-025",
                        "revision": 3,
                    }
                ],
            }
            for index in range(1, 5)
        ],
    }
    request_id = "fixture-request-" + "A" * 79
    trace["calls"][2]["supplier_attempts"] = [
        {
            "role": "empty_recovery" if retry else "initial",
            "preprocessing": "gain-v1" if retry else "pcm16-v1",
            "provider_request_id": request_id if retry else "fixture-initial",
            "outcome": "text" if retry else "empty",
            "duration_seconds": "2.22",
            "audio_seconds": "2.22",
            "input_tokens": 0,
            "output_tokens": 0,
            "pages": 0,
            "amount": "0.00000000",
            "currency": "CNY",
        }
        for retry in (False, True)
    ]
    api["/api/v1/prompt-versions/" + version] = {
        "id": version,
        "template_id": live,
        "revision": 3,
        "body": "历史校对模板",
        "state": "retired",
    }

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
        elif path == endpoint + "/trace":
            section = parse_qs(url.query)["section"][0]
            trace_reads.append(section)
            if section == "slice":
                route.fulfill(
                    json={
                        "slice_scope": {
                            "live_session_id": live,
                            "part_no": 1,
                            "sequence": 56,
                            "source_task_id": item["id"],
                        },
                        "items": [
                            {
                                "id": item["id"],
                                "kind": item["kind"],
                                "stage": item["kind"],
                                "state": "SUCCESS",
                                "match": "segment",
                                "versions": [],
                            },
                            {
                                "id": task(3)["id"],
                                "kind": "live.analysis",
                                "stage": "live.topics",
                                "state": "QUEUED",
                                "match": "input",
                                "versions": [
                                    {
                                        "id": version,
                                        "kind": "corrected",
                                        "revision": 2,
                                        "role": "input",
                                    }
                                ],
                            },
                        ],
                        "total_count": 2,
                        "next_cursor": None,
                    }
                )
                return
            rows = trace[section]
            route.fulfill(
                json={"items": rows, "next_cursor": None, "total_count": len(rows)}
            )
        elif path in api:
            route.fulfill(json=api[path])
        elif path in (
            "/api/v1/stream",
            contents + "/timeline",
            contents + "/live-summary",
            "/favicon.ico",
            "/favicon.svg",
        ) or path.startswith("/api/v1/external-services"):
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
    expect(panel.get_by_text("¥0.00000001 · 待对账")).to_be_visible()
    expect(panel.get_by_text("10 秒", exact=True)).to_be_visible()
    expect(panel.get_by_text("live_segment.correct", exact=True)).not_to_be_visible()
    for action in ("重跑", "删除任务记录", "更多操作", "暂停", "恢复", "取消"):
        expect(panel.get_by_role("button", name=action, exact=True)).to_have_count(0)
    expect(panel.locator("header")).to_contain_text("海风财经")
    expect(panel.locator("header")).to_contain_text("逐字稿校对")
    expect(panel.locator("h1")).to_contain_text("盘后复盘与下周市场展望")
    expect(panel.locator("h1").get_by_role("link")).to_have_count(0)
    locate = panel.locator("header").get_by_role("link", name="定位分片")
    expect(locate).to_have_attribute("href", "/live/" + live)
    expect(panel.get_by_text("第 1 次尝试")).to_be_hidden()
    focus = panel.get_by_role("region", name="当前修改")
    expect(panel.get_by_text("输入原稿 V3")).to_be_visible()
    expect(panel.get_by_text("本次校对 V2")).to_be_visible()
    expect(panel.get_by_text("当前稿已由人工修改", exact=False)).to_be_visible()
    expect(focus.locator("del")).to_have_text("上正指数")
    expect(focus.locator("ins")).to_have_text("上证指数")
    expect(focus).to_contain_text("指数名称校对")
    assert focus.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    if len(sys.argv) > 1:
        focus.screenshot(path=Path(sys.argv[1]) / f"task-correction-{width}.png")
    panel.get_by_role("button", name="下一处", exact=True).click()
    expect(focus).to_contain_text("财经术语校对")
    panel.get_by_role("button", name="上一处", exact=True).click()
    panel.get_by_role("button", name="校对后", exact=True).click()
    expect(panel.locator('p[aria-label="校对后逐字稿"]')).to_be_visible()
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-default-{width}.png")
    for name in ("校对后", "原文", "差异对比"):
        tab = panel.get_by_role("button", name=name, exact=True)
        expect(tab.locator('svg[aria-hidden="true"]')).to_be_visible()
    panel.get_by_role("button", name="差异对比").click()
    panel.get_by_role("button", name="全文", exact=True).click()
    expect(panel.locator('p[aria-label="差异对比"] del')).to_have_count(2)
    panel.locator("button[data-change]").nth(1).press("Enter")
    expect(focus).to_contain_text("财经术语校对")
    panel.get_by_role("button", name="上一处", exact=True).click()
    panel.get_by_role("button", name="全文", exact=True).click()

    expect(panel.get_by_text("差异 1 / 2")).to_be_visible()
    panel.get_by_role("button", name="上一处", exact=True).click()
    expect(panel.get_by_text("差异 2 / 2")).to_be_visible()
    panel.get_by_role("button", name="下一处", exact=True).click()
    expect(panel.get_by_text("差异 1 / 2")).to_be_visible()

    def check():
        assert panel.evaluate(
            """el => [el, ...el.querySelectorAll('section, details[open]')]
            .every(x => x.scrollWidth <= x.clientWidth + 1)"""
        ), width

    check()
    # 对照只复制只读视图，原任务的差异定位、标签和网址保持不变。
    if width >= 1024:
        current = page.get_by_role("tab", selected=True)
        current.press("Shift+F10")
        page.get_by_role("menuitem", name="复制视图并对照").click()
        split = page.get_by_role("separator", name="调整对照列宽")
        other = page.get_by_role("region", name="对照视图")
        expect(other.get_by_role("button", name="退出对照")).to_be_focused()
        expect(other.get_by_role("region", name="当前修改")).to_be_visible()
        other.get_by_role("button", name="校对后", exact=True).click()
        expect(other.locator('p[aria-label="校对后逐字稿"]')).to_be_visible()
        page.wait_for_function(
            """() => {
                const panes = document.querySelectorAll('[data-workspace-scroll]');
                return panes.length === 2 && [...panes].every(pane => {
                    const title = pane.querySelector('.detail-header');
                    if (!title) return false;
                    const h = title.getBoundingClientRect().height;
                    const fits = innerHeight >= 620 && h <= pane.clientHeight / 4;
                    const offset = title.parentElement.style.getPropertyValue('--detail-height');
                    return title.hasAttribute('data-pinned') === fits &&
                        Math.abs(parseFloat(offset) - (fits ? h : 0)) < 1;
                });
            }""",
            timeout=5000,
        )
        other.get_by_role("button", name="原文", exact=True).click()
        expect(other.locator('p[aria-label="原文"]')).to_be_visible()
        expect(page.locator("#app-workspace").get_by_text("差异 1 / 2")).to_be_visible()
        split.press("ArrowLeft")
        expect(split).not_to_have_attribute("aria-valuenow", "50")
        split.press("Enter")
        expect(split).to_have_attribute("aria-valuenow", "50")
        box = split.bounding_box()
        assert box is not None
        split.hover(position={"x": box["width"] / 2, "y": 64})
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] / 2 + 50, box["y"] + 64, steps=6)
        page.mouse.up()
        # 连续指针事件可以推迟到下一帧。语义和实际分隔线位置都须向右变化。
        page.wait_for_function(
            """x => {
                const bar = document.querySelector('[role="separator"][aria-label="调整对照列宽"]');
                return bar && Number(bar.getAttribute('aria-valuenow')) > 50 &&
                    bar.getBoundingClientRect().left > x;
            }""",
            arg=box["x"],
            timeout=5000,
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert other.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        if len(sys.argv) > 1:
            page.screenshot(path=Path(sys.argv[1]) / f"task-compare-{width}.png")
        if native_zoom:
            split.focus()
            check_zoom(page, width)
        else:
            other.get_by_role("button", name="退出对照").click()
        expect(other).to_have_count(0)
        expect(page.locator("#app-workspace")).to_be_focused()
        expect(current).to_have_count(1)
        expect(page).to_have_url("https://tasks.invalid" + task_path)
        expect(panel.get_by_text("差异 1 / 2")).to_be_visible()
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-detail-{width}.png")
    overview = panel.get_by_role("region", name="执行概况")
    outputs = panel.get_by_role("region", name="实际处理结果")
    # 退出对照后工作区会重新排版，两块必须在同一帧量取。
    expect(outputs).to_be_visible()
    expect(overview).to_be_visible()
    boxes = outputs.or_(overview).evaluate_all(
        """sections => Object.fromEntries(sections.map(section => [
            section.getAttribute("aria-label"), section.getBoundingClientRect().toJSON()
        ]))"""
    )
    result_box, overview_box = boxes["实际处理结果"], boxes["执行概况"]
    assert abs(overview_box["width"] - result_box["width"]) < 2, boxes
    assert result_box["y"] < overview_box["y"], boxes
    expect(panel.get_by_text("执行步骤", exact=True)).to_be_hidden()
    # 费用待核可直接查调用，未发生失败时不显示空的异常记录入口。
    expect(overview.get_by_role("button", name="查看异常记录")).to_have_count(0)
    fee = overview.get_by_role("button", name="查看调用信息")
    fee.press("Enter")
    calls = page.get_by_role("dialog", name="更多详情").get_by_role(
        "region", name="调用信息"
    )
    expect(calls).to_be_focused()
    expect(page.get_by_role("button", name="定位到调用信息")).to_have_attribute(
        "aria-current", "location"
    )
    expect(
        calls.get_by_role("heading", name="调用信息", exact=True)
    ).to_be_in_viewport()
    page.keyboard.press("Escape")
    expect(fee).to_be_focused()
    trigger = panel.locator("header").first.get_by_role("button", name="更多详情")
    expect(trigger).to_be_visible()
    expect(trigger).to_have_attribute("aria-haspopup", "dialog")
    panel_box = panel.bounding_box()
    trigger_box = trigger.bounding_box()
    assert panel_box
    assert trigger_box
    assert (
        trigger_box["x"] + trigger_box["width"]
        > panel_box["x"] + panel_box["width"] * 0.7
    )
    expect(panel.get_by_role("dialog", name="更多详情")).to_have_count(0)
    trigger.click()
    drawer = page.get_by_role("dialog", name="更多详情")
    expect(drawer).to_be_visible()
    expect(drawer).to_be_in_viewport(ratio=1)
    drawer_box = drawer.bounding_box()
    viewport = page.viewport_size
    assert drawer_box
    assert viewport
    right_gap = viewport["width"] - (drawer_box["x"] + drawer_box["width"])
    assert 0 <= right_gap <= 20, (right_gap, drawer_box, viewport)
    assert drawer_box["height"] >= viewport["height"] - 1
    assert drawer.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    navigation = drawer.get_by_role("navigation", name="详情内定位")
    body = drawer.locator('[data-dialog-section="body"]')
    active_section = navigation.locator('[aria-current="location"]')
    expect(active_section).to_have_text("执行过程")
    expect(drawer.get_by_role("tablist")).to_have_count(0)
    expect(drawer.locator("details")).to_have_count(0)
    expect(drawer.locator("h3")).to_have_text(["执行过程", "调用信息", "关联任务"])
    for title in ("执行步骤", "调用明细", "模型与版本"):
        expect(drawer.get_by_role("heading", name=title, level=4)).to_have_class(
            "sr-only"
        )
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-trace-default-{width}.png")
    history = drawer.get_by_role("region", name="执行记录")
    expect(history.get_by_text("执行 ID", exact=True)).to_be_visible()
    phases = drawer.get_by_role("list", name="任务阶段")
    expect(phases).to_be_visible()
    expect(phases.get_by_text("耗时 315 毫秒")).to_be_visible()
    expect(phases.get_by_text("第 1 次执行")).to_be_visible()
    expect(phases.get_by_text("时间未知")).to_be_visible()
    expect(drawer.get_by_text("3 个节点", exact=True)).to_have_count(0)
    expect(drawer.get_by_text("共 6 条调用记录")).to_be_visible()
    expect(
        drawer.get_by_text(
            "真实模型校对会在同一次请求中携带冻结的财经词库", exact=False
        )
    ).to_be_visible()
    expect(drawer.get_by_text("fixture 调用 · 2 条记录")).to_be_visible()
    expect(drawer.get_by_text("输入 123 Token · 输出 42 Token")).to_have_count(0)
    drawer.get_by_role("button", name="展开其余 1 条fixture 调用记录明细").click()
    expect(drawer.get_by_text("输入 123 Token · 输出 42 Token")).to_be_visible()
    asr_group = drawer.get_by_role("button", name="展开音频转写 4 条记录明细")
    expect(asr_group).to_be_visible()
    expect(drawer.get_by_text("音频 4.44 秒")).to_have_count(0)
    asr_group.click()
    expect(
        drawer.get_by_role("button", name="收起音频转写 4 条记录明细")
    ).to_be_visible()
    expect(drawer.get_by_text("音频 4.44 秒")).to_have_count(4)
    technical = drawer.get_by_role("button", name="查看调用 #9faa5555 技术标识")
    expect(drawer.get_by_text("调用 #9faa5555", exact=False)).to_have_count(0)
    technical.click()
    expect(drawer.get_by_text("调用 #9faa5555", exact=False)).to_be_visible()
    expect(drawer.get_by_role("button", name="复制运行编号")).to_be_visible()
    count = trace_reads.count("calls")
    expect(drawer.get_by_text(request_id, exact=False)).to_have_count(0)
    drawer.get_by_role("button", name="按请求号查找").click()
    request = drawer.get_by_role("textbox", name="供应商请求号")
    request.fill(request_id)
    request.press("Enter")
    marker = drawer.get_by_text("匹配请求 · 第 1 次尝试 · 空文本恢复")
    expect(marker).to_be_focused()
    expect(marker).to_be_in_viewport()
    expect(drawer.get_by_text("供应商请求 #" + request_id)).to_be_visible()
    expect(drawer.get_by_text("供应商请求 #fixture-initial")).to_have_count(0)
    expect(drawer.get_by_text("调用 #9faa5555", exact=False)).to_be_visible()
    assert page.evaluate(
        "value => ![location.href, JSON.stringify(localStorage), "
        "JSON.stringify(sessionStorage)].some(text => text.includes(value))",
        request_id,
    )
    assert trace_reads.count("calls") == count
    assert drawer.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    drawer.get_by_role("button", name="按请求号查找").click()
    expect(marker).to_have_count(0)
    expect(drawer.get_by_role("link", name="上游", exact=False)).to_have_attribute(
        "href", "/tasks/" + version
    )
    expect(drawer.get_by_role("region", name="上游来源")).to_contain_text("上游")
    expect(drawer.get_by_text("结果版本（1 个）", exact=True)).to_have_count(0)
    expect(drawer.get_by_text("模型回执版本 model-v3", exact=True)).to_have_count(0)
    drawer.get_by_role(
        "button", name="展开PT-025 · 第 1 次尝试的模型、版本与冻结模板", exact=True
    ).click()
    expect(drawer.get_by_text("模型回执版本 model-v3", exact=True)).to_be_visible()
    expect(drawer.get_by_text("历史校对模板", exact=True)).to_have_count(0)
    drawer.get_by_role("button", name="查看冻结模板 PT-025 · V3", exact=True).click()
    expect(drawer.get_by_text("历史校对模板", exact=True)).to_be_visible()
    widen = drawer.get_by_role("button", name="加宽详情")
    if width >= 640:
        widen.click()
        expect(drawer).to_have_css("width", f"{min(840, width - 16)}px")
        assert navigation.evaluate(
            """nav => {
                const header = nav.parentElement;
                const style = getComputedStyle(header);
                return nav.offsetWidth === header.clientWidth -
                    parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            }"""
        )
        expect(drawer.get_by_text("历史校对模板", exact=True)).to_be_visible()
        drawer.get_by_role("button", name="恢复默认宽度").click()
        expect(drawer).to_have_css("width", "440px")
    else:
        expect(widen).to_be_hidden()
        expect(drawer).to_have_css("width", f"{width}px")
    for title in ("关联任务", "调用信息", "执行过程"):
        navigation.get_by_role("button", name="定位到" + title).press("Enter")
        expect(active_section).to_have_text(title)
        expect(drawer.get_by_role("region", name=title, exact=True)).to_be_focused()
        expect(drawer.get_by_role("heading", name=title, level=3)).to_be_in_viewport()
    assert drawer.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    body.evaluate("""el => {
        const calls = el.querySelector('section[aria-label="调用信息"]');
        el.scrollTop += calls.getBoundingClientRect().top - el.getBoundingClientRect().top + 48;
    }""")
    expect(active_section).to_have_text("调用信息")
    body.evaluate("el => el.scrollTop = el.scrollHeight")
    expect(active_section).to_have_text("关联任务")
    body.evaluate("el => el.scrollTop = 0")
    expect(active_section).to_have_text("执行过程")
    expect(drawer.get_by_text("live_segment.correct", exact=True)).to_have_count(0)
    expect(drawer.get_by_text("技术详情", exact=True)).to_have_count(0)
    expect(drawer.get_by_text("任务 ID", exact=True)).to_have_count(0)
    page.wait_for_function("() => true")
    assert set(trace_reads) == set(trace), (trace_reads, trace)
    check()
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-trace-{width}.png")
    page.keyboard.press("Escape")
    expect(drawer).to_have_count(0)
    expect(trigger).to_be_focused()
    quick = panel.get_by_role("button", name="同片追溯")
    quick.click()
    expect(drawer.get_by_role("region", name="关联任务")).to_be_focused()
    expect(active_section).to_have_text("关联任务")
    expect(drawer.get_by_text("输入校对稿 V2")).to_be_visible()
    expect(drawer.get_by_role("button", name="同片追溯")).to_be_in_viewport()
    assert drawer.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-slice-{width}.png")
    page.keyboard.press("Escape")
    expect(drawer).to_have_count(0)
    expect(quick).to_be_focused()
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
        meta.update(
            result_detail=None, result_preview=None, result_summary=None, bills=[]
        )
        attempt = api[endpoint + "/attempts"]["items"][0]
        attempt.update(state="FAILED", error_code="MEDIA_MISSING")
        page.goto("https://tasks.invalid" + task_path)
        failure = panel.get_by_role("alert")
        expect(failure).to_contain_text("MEDIA_MISSING")
        expect(failure).to_contain_text("请检查所需音频或逐字稿是否可用")
        action = failure.get_by_role("link", name="前往处理 · 直播详情")
        expect(action).to_have_attribute("href", "/live/" + meta["live_session_id"])
        expect(failure).to_be_in_viewport(ratio=1)
        expect(panel.get_by_role("region", name="实际处理结果")).to_have_count(0)
        check()
        if len(sys.argv) > 1:
            page.screenshot(path=Path(sys.argv[1]) / f"task-failure-{width}.png")
        action.click()
        expect(page).to_have_url(
            "https://tasks.invalid/live/" + meta["live_session_id"]
        )
        item.update(attempt_no=2, missing_inputs=[])
        attempt.update(attempt_no=2)
        meta.update(
            historical_state="RECOVERED",
            recovery_task_id=version,
            issue_history={
                "failure_count": 2,
                "retry_succeeded": False,
                "groups": [
                    {
                        "state": "FAILED",
                        "code": "MEDIA_MISSING",
                        "count": 2,
                        "first_attempt": 1,
                        "last_attempt": 2,
                        "first_at": "2026-12-10T01:00:00Z",
                        "last_at": "2026-12-10T02:00:00Z",
                    }
                ],
            },
        )
        page.goto("https://tasks.invalid" + task_path)
        status = panel.get_by_role("region", name="任务状态")
        expect(status).to_contain_text("历史失败已恢复")
        expect(status).not_to_contain_text("MEDIA_MISSING")
        expect(status.get_by_role("link", name="查看后继任务")).to_have_attribute(
            "href", f"/tasks/{version}"
        )
        history_button = panel.get_by_role("button", name="查看异常记录")
        history_button.click()
        expect(drawer.get_by_role("region", name="执行过程")).to_be_focused()
        history = drawer.get_by_role("region", name="异常与恢复历史")
        expect(history).to_contain_text("MEDIA_MISSING")
        expect(history).to_contain_text("首次 · 第 1 次尝试")
        expect(history).to_contain_text("末次 · 第 2 次尝试")
        assert drawer.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        if len(sys.argv) > 1:
            history.screenshot(path=Path(sys.argv[1]) / f"task-issues-{width}.png")
        page.keyboard.press("Escape")
        expect(history_button).to_be_focused()
        for key in ("historical_state", "recovery_task_id", "issue_history"):
            meta.pop(key)
        item.update(attempt_no=1)
        attempt.update(attempt_no=1)
        item.update(
            state="WAITING_AUTH",
            reason="platform_authorization_required",
            missing_inputs=[],
        )
        attempt.update(state="ABORTED", error_code="platform_authorization_required")
        page.goto("https://tasks.invalid" + task_path)
        panel.get_by_role("button", name="前往处理 · 平台授权").click()
        expect(page.get_by_role("dialog", name="平台授权")).to_be_visible()
        page.keyboard.press("Escape")
        item.update(
            state="RUNNING",
            progress=0.42,
            reason=None,
            missing_inputs=[],
            cancel_allowed=True,
        )
        attempt.update(
            state="RUNNING", error_code=None, ended_at=None, duration_ms=None
        )
        page.reload()
        expect(panel.get_by_role("progressbar")).to_be_in_viewport(ratio=1)
        expect(panel.get_by_text("42%", exact=True)).to_be_visible()
        assert panel.locator("h1").evaluate(
            "el => el.scrollWidth <= el.clientWidth + 1"
        )
        expect(panel.get_by_role("region", name="实际处理结果")).to_have_count(0)
        check()
        if len(sys.argv) > 1:
            page.screenshot(path=Path(sys.argv[1]) / f"task-running-{width}.png")
    api[contents + "/live-summary"] = {
        "session_id": live,
        "content_id": item["content_id"],
        "task_id": "00000000-0000-4000-8000-000000000444",
        "version": "f" * 64,
        "title": "本场正式报告",
        "brief": {"heading": "概览", "text": "追溯至本场逐字稿。", "anchor_ids": []},
        "sections": [],
        "citations": [],
        "gaps": [],
        "limitations": [],
        "transcribed_bps": None,
        "partial": True,
        "simulated": False,
    }
    item.update(
        kind="live.summary",
        state="SUCCESS",
        progress=1,
        reason=None,
        missing_inputs=[],
        result_version_ids=[],
        attempt_no=1,
    )
    meta.update(
        result_detail={
            "version_id": None,
            "text": "办公室相配与表态顾虑的补充\n\n办公室宜与身份相称。",
            "source_text": None,
            "edits": None,
            "title": "办公室相配与表态顾虑的补充",
            "brief": "办公室宜与身份相称。",
            "sections": [
                {"heading": "要点｜办公室相配", "text": "办公室不必金碧辉煌。"}
            ],
        },
        result_preview="办公室宜与身份相称。",
        result_summary="办公室相配与表态顾虑的补充",
        playback_start_ms=None,
        scope="整场 · 补充",
        bills=[
            {
                "currency": "CNY",
                "amount": "0.053984",
                "tokens": 165,
                "estimated": False,
                "pending": False,
                "unknown": False,
            }
        ],
    )
    api[endpoint + "/attempts"]["items"][0].update(
        state="SUCCEEDED",
        error_code=None,
        ended_at=item["updated_at"],
        duration_ms=10000,
    )
    page.goto("https://tasks.invalid" + task_path)
    expect(panel.locator("h1")).to_contain_text("盘后复盘与下周市场展望")
    expect(panel.locator("header")).to_contain_text("下播整场总结")
    expect(panel.locator("header")).to_contain_text("整场 · 补充")
    outputs = panel.get_by_role("region", name="实际处理结果")
    expect(outputs).to_contain_text("本步产出")
    expect(outputs).to_contain_text("办公室相配与表态顾虑的补充")
    expect(outputs).to_contain_text("办公室不必金碧辉煌。")
    expect(outputs.get_by_role("link", name="查看整场总结")).to_have_count(0)
    expect(
        panel.locator("header").get_by_role("link", name="查看整场总结")
    ).to_have_attribute("href", "/live/" + live)
    overview = panel.get_by_role("region", name="执行概况")
    expect(overview).to_contain_text("¥0.053984")
    expect(overview.get_by_text("10 秒", exact=True)).to_be_visible()
    expect(overview.get_by_text("最近更新")).to_have_count(0)
    expect(panel.locator("h1").get_by_role("link")).to_have_count(0)
    assert overview.evaluate(
        "el => el.clientWidth >= el.closest('[data-testid]').clientWidth - 4"
    )
    check()
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-summary-{width}.png")

    # 一次成功调用且账单一致，只展示一份费用。直接依赖同时是同场任务。
    assert panel.locator("header").evaluate("""header => {
        const result = header.querySelector('a[href^="/live/"]');
        const more = header.querySelector('button[aria-haspopup="dialog"]');
        return result.offsetHeight === more.offsetHeight;
    }""")
    trace["calls"] = [
        {**trace["calls"][0], "amount": "0.053984", "model_id": "model-v3"}
    ]
    trace["versions"] = [{**trace["versions"][0], "model_id": "model-v3"}]
    trace["relations"].append({**trace["relations"][0], "relation": "related"})
    trigger.click()
    expect(drawer.get_by_text("¥0.053984", exact=True)).to_have_count(1)
    expect(drawer.get_by_text("共 1 条调用记录")).to_have_count(0)
    expect(
        drawer.get_by_role(
            "button", name="展开PT-025 · 第 1 次尝试的模型、版本与冻结模板"
        )
    ).to_have_attribute("aria-expanded", "false")
    links = drawer.get_by_role("region", name="关联任务").get_by_role("link")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("上游 · 同场生成")
    if len(sys.argv) > 1:
        drawer.screenshot(path=Path(sys.argv[1]) / f"single-call-{width}.png")
    execution = drawer.get_by_role("region", name="执行记录")
    attempt_toggle = execution.get_by_role("button", name="执行成功 · 查看执行记录")
    expect(attempt_toggle).to_have_attribute("aria-expanded", "false")
    expect(execution.get_by_text("执行 ID", exact=True)).to_have_count(0)
    attempt_toggle.press("Enter")
    expect(execution.get_by_text("执行 ID", exact=True)).to_be_visible()
    execution.get_by_role("button", name="隐藏执行记录").press("Space")
    expect(attempt_toggle).to_be_focused()
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()

    # 复现长计价说明、五段提示词与两笔调用，宽度切换保留展开内容。
    trace["calls"] = [
        {
            **trace["calls"][0],
            "id": identity,
            "provider": "deepseek",
            "model_id": "deepseek-flash",
            "model_version": None,
            "input_tokens": inputs,
            "output_tokens": outputs,
            "amount": amount,
            "cost_sources": [{"source": "reported", "amount": amount}],
            "prompt_snapshot": {
                "messages": [{"role": "user", "kind": "input", "content": "合成输入"}]
                * count,
                "messages_hash": "a" * 64,
            },
        }
        for identity, inputs, outputs, amount, count in [
            (version, 21138, 2699, "0.01261624", 5),
            (live, 19810, 6381, "0.02689432", 3),
        ]
    ]
    meta["bills"][0].update(amount="0.03951056", tokens=50028)
    page.reload()
    trigger.click()
    navigation.get_by_role("button", name="定位到调用信息").click()
    expect(drawer.get_by_text("¥0.01261624 · 按供应商报告用量计价")).to_be_visible()
    settled = drawer.get_by_text("已结算", exact=True)
    expect(settled).to_have_count(2)
    assert settled.evaluate_all("""items => items.every(el =>
      el.offsetHeight <= parseFloat(getComputedStyle(el).lineHeight))""")
    assert body.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    if len(sys.argv) > 1:
        drawer.screenshot(path=Path(sys.argv[1]) / f"two-calls-{width}.png")
    if width >= 640:
        widen.click()
        expect(active_section).to_have_text("调用信息")
        if len(sys.argv) > 1:
            drawer.screenshot(path=Path(sys.argv[1]) / f"two-calls-wide-{width}.png")
        drawer.get_by_role("button", name="恢复默认宽度").click()
    toggle = drawer.get_by_role("button", name="查看编译后的提示词 5 段消息")
    toggle.press("Enter")
    expect(drawer.get_by_text("合成输入")).to_have_count(5)
    if width >= 640:
        widen.click()
        expect(drawer.get_by_text("合成输入")).to_have_count(5)
        expect(active_section).to_have_text("调用信息")
        assert body.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        if len(sys.argv) > 1:
            drawer.screenshot(path=Path(sys.argv[1]) / f"wide-calls-{width}.png")
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()

    # 任务声明了结果版本，但 API 未能核对归属。不能借同场另一报告显示预览或覆盖。
    item.update(result_version_ids=[version], outcome=None)
    meta.update(result_detail=None, result_preview=None, result_summary=None)
    page.reload()
    expect(panel.locator("h1").get_by_role("link")).to_have_attribute(
        "href", "/live/" + live
    )
    expect(panel.get_by_role("link", name="查看整场总结")).to_have_count(0)
    expect(panel.get_by_text("办公室宜与身份相称。")).to_have_count(0)
    expect(panel.get_by_text("追溯至本场逐字稿。")).to_have_count(0)
    expect(panel.get_by_text("以下缺口来自生成结果时使用的源材料。")).to_have_count(0)
    check()

    item.update(
        result_version_ids=[],
        kind="prompt.test.topics",
        state="SUCCESS",
        progress=1,
        attempt_no=1,
        result_resource_url="/prompts/" + live,
    )
    meta.update(
        result_detail=None,
        result_preview=None,
        result_summary=None,
        scope=None,
        review_detail={
            "mode": "provider",
            "task_code": "PT-003",
            "sample_version_ids": [version],
            "baseline": {
                "valid": True,
                "output": {"operations": [{"op": "keep"}]},
                "reason": None,
                "elapsed_ms": 4382,
                "model": "deepseek-flash",
                "agent_run_id": None,
                "input_tokens": 3795,
                "output_tokens": 176,
                "cost_cny": "0.00899800",
                "cost_unknown": False,
            },
            "candidate": {
                "valid": True,
                "output": {"operations": [{"op": "add"}]},
                "reason": None,
                "elapsed_ms": 2279,
                "model": "deepseek-flash",
                "agent_run_id": None,
                "input_tokens": 4090,
                "output_tokens": 144,
                "cost_cny": "0.00933200",
                "cost_unknown": False,
            },
            "safe_to_review": True,
        },
    )
    page.goto("https://tasks.invalid" + task_path)
    expect(panel.locator("header")).to_contain_text("实时主题时间轴 A/B 评测")
    outputs = panel.get_by_role("region", name="实际处理结果")
    expect(outputs.get_by_text("A/B 评测通过", exact=True)).to_be_visible()
    expect(outputs.get_by_text("真实模型 · 1 个历史样本", exact=True)).to_be_visible()
    baseline = outputs.get_by_role("region", name="基线 A")
    candidate = outputs.get_by_role("region", name="候选 B")
    expect(baseline).to_contain_text("4.38 秒")
    expect(baseline).to_contain_text("¥0.008998")
    expect(candidate).to_contain_text("2.28 秒")
    expect(candidate).to_contain_text("¥0.009332")
    expect(outputs.locator("pre")).to_have_count(0)
    outputs.get_by_role("button", name="查看基线 A 输出", exact=True).click()
    expect(baseline.locator("pre")).to_contain_text('"op": "keep"')
    expect(candidate.locator("pre")).to_have_count(0)
    check()
    if len(sys.argv) > 1:
        page.screenshot(path=Path(sys.argv[1]) / f"task-review-{width}.png")
    assert not errors, errors
    print(f"{width}×{height} 任务详情、评测结果、按需追溯及缺口提示通过")


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            for width, height in [
                (320, 640),
                (1280, 800),
                (1024, 768),
                (768, 1024),
                (390, 844),
            ]:
                context = browser.new_context(
                    service_workers="block",
                    viewport={"width": width, "height": height},
                    reduced_motion="reduce",
                    is_mobile=width < 700,
                    has_touch=width < 700,
                )
                verify(context, width, height)
                context.close()
        finally:
            browser.close()
        with tempfile.TemporaryDirectory() as profile:
            isolated = pw.chromium.launch_persistent_context(
                profile,
                channel="chrome",
                chromium_sandbox=True,
                headless=True,
                service_workers="block",
                reduced_motion="reduce",
                viewport={"width": 1440, "height": 900},
            )
            try:
                verify(isolated, 1440, 900, native_zoom=True)
            finally:
                isolated.close()
