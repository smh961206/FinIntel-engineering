"""下播等待、回放控件与正式总结替换的桌面和手机浏览器回归。"""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Route, expect, sync_playwright
from test_live_lookup import line

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://summary-brief.invalid"


def verify(browser: Browser, bundle: Path, width: int, height: int) -> None:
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
    session_id = "00000000-0000-4000-8000-000000000122"
    content_id = "00000000-0000-4000-8000-000000000123"
    session = {
        "id": session_id,
        "content_id": content_id,
        "creator_id": "00000000-0000-4000-8000-000000000021",
        "platform": "bilibili",
        "platform_state": "OFFLINE",
        "session_state": "CLOSED",
        "recording_state": "STOPPED",
        "recording_stop_reason": "STREAM_ENDED",
        "ai_state": "RUNNING",
        "started_at": "2026-12-24T00:00:00Z",
        "ended_at": "2026-12-24T01:04:02Z",
        "recorded_ms": 3_842_000,
        "recording_elapsed_ms": 3_842_680,
        "recording_validation_state": "PARTIAL",
        "lag_ms": None,
        "revision": 1,
        "detected_at": "2026-12-24T00:00:00Z",
        "recording_runs": [
            {
                "run_no": 1,
                "started_at": "2026-12-24T00:00:01Z",
                "first_at": "2026-12-24T00:00:03Z",
                "stalled_at": "2026-12-24T00:15:20Z",
                "recovered_at": "2026-12-24T00:15:27Z",
                "last_at": "2026-12-24T01:04:01Z",
                "ended_at": "2026-12-24T01:04:02Z",
                "first_registered_at": "2026-12-24T01:04:04Z",
                "stop_reason": "STREAM_ENDED",
                "protocol": "FLV",
                "archive": "FINAL",
                "input_parts": 2,
                "input_bytes": 320000000,
                "ts_count": 640,
                "ts_bytes": 332000000,
                "mkv_count": 64,
                "mkv_bytes": 319000000,
                "retired": False,
            }
        ],
        "recording_quality": {
            "runs": 1,
            "verified_gap_count": 1,
            "last_protocol": "FLV",
            "first_media_ms": 702,
            "last_recovery_ms": None,
            "longest_receipt_interval_ms": None,
            "verified_gap_ms": 523,
            "incomplete": False,
            "dns_failed_candidates": 0,
            "hls_stalls": 0,
        },
        "analysis_progress": {
            "audio_bps": 9900,
            "audio_gap_count": 1,
            "audio_gaps": [{"start_ms": 1069973, "end_ms": 1081655}],
            "transcript_gap_count": 2,
            "transcript_bps": 10000,
            "correction_bps": 10000,
            "timeline_bps": 9999,
            "summary_state": "WAITING",
            "summary_message": "关场后音频仍在登记或核验，完成后再生成整场总结。",
            "task_id": None,
        },
    }
    timeline = {
        "version_id": "00000000-0000-4000-8000-000000000124",
        "content_id": content_id,
        "entries": [
            {
                "entry_key": "first",
                "position": 0,
                "heading": "早盘银行板块走势与成交量变化",
                "summary": "银行板块率先走强，随后跟随成交量观察延续性。",
                "state": "CLOSED",
                "part_no": 1,
                "start_ms": 65_000,
                "end_ms": 245_000,
                "anchor_ids": [],
            },
            {
                "entry_key": "second",
                "position": 1,
                "heading": "尾盘风险",
                "summary": "尾盘需留意冲高回落与量能变化。",
                "state": "CLOSED",
                "part_no": 2,
                "start_ms": 3_725_000,
                "end_ms": 3_842_000,
                "anchor_ids": [],
            },
        ],
        "missing_ranges": [],
    }
    assembled = width < 768
    final = {
        "task_id": "00000000-0000-4000-8000-000000000126",
        "session_id": session_id,
        "content_id": content_id,
        "version": "1" * 64,
        "partial": assembled,
        "simulated": False,
        "title": "下播分章汇编" if assembled else "正式整场总结",
        "brief": {"heading": "核心摘要", "text": "正式稿已发布。", "anchor_ids": []},
        "sections": [
            {"heading": "分章补充 · 开场", "text": "早盘回顾。", "anchor_ids": []},
            {"heading": "结论｜留意量能", "text": "观察量能变化。", "anchor_ids": []},
            {"heading": "专题｜早盘板块", "text": "板块走强。", "anchor_ids": []},
            {"heading": "专题|尾盘表现", "text": "冲高回落。", "anchor_ids": []},
        ]
        if assembled
        else [],
        "citations": [],
        "gaps": [],
        "transcribed_bps": 10000,
        "limitations": ["详述未完成，按已校验分章汇编。"] if assembled else [],
    }
    state = {"final": False}
    with TemporaryDirectory() as tmp:
        clip = Path(tmp) / "fixture.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "color=size=160x90:rate=5",
                "-t",
                "300",
                "-c:v",
                "libx264",
                "-g",
                "10",
                "-threads",
                "1",
                "-movflags",
                "+faststart",
                str(clip),
            ],
            check=True,
            timeout=20,
        )
        media = clip.read_bytes()
    live_path = "/live/" + session_id
    content_path = "/api/v1/contents/" + content_id
    api = {
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/creators": {"items": [], "accounts": [], "next_cursor": None},
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/live-sessions": {"items": [], "next_cursor": None},
        "/api/v1/live-sessions/" + session_id: session,
        "/api/v1/live-sessions/" + session_id + "/bookmarks": {
            "revision": 0,
            "items": [],
        },
        "/api/v1/live-sessions/" + session_id + "/playback": {
            "session_id": session_id,
            "media_gaps": [
                {
                    "kind": "GAP",
                    "segment_id": None,
                    "start_ms": 30000,
                    "end_ms": 30523,
                    "gap_cause": "DISCONNECT",
                    "gap_precision": "PTS",
                }
            ],
            "items": [
                {
                    "kind": "VIDEO",
                    "segment_id": "fixture",
                    "start_ms": 0,
                    "end_ms": 300000,
                }
            ],
        },
        content_path + "/transcript": {"items": [], "next_cursor": None},
        content_path + "/timeline": timeline,
        **CONFIG_STATUS_API,
    }
    errors: list[str] = []

    previews: list[str] = []

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "summary-brief.invalid" or route.request.method != "GET":
            errors.append(route.request.method + " " + path)
            route.abort()
        elif path == live_path:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path == "/api/v1/live-sessions/" + session_id + "/playback/fixture":
            interval = route.request.headers.get("range")
            headers = {"Accept-Ranges": "bytes"}
            data = media
            if interval:
                left, right = interval.removeprefix("bytes=").split("-")
                first, last = int(left), min(int(right or len(data) - 1), len(data) - 1)
                headers["Content-Range"] = f"bytes {first}-{last}/{len(data)}"
                data = data[first : last + 1]
            route.fulfill(
                body=data,
                headers=headers,
                status=206 if interval else 200,
                content_type="video/mp4",
            )
        elif path == "/api/v1/live-sessions/" + session_id + "/cleanup-preview":
            previews.append(route.request.method)
            if len(previews) == 1:
                route.fulfill(status=503, json={})
                return
            protected = len(previews) == 2
            route.fulfill(
                json={
                    "session_id": session_id,
                    "checked_at": "2026-12-24T01:05:13Z",
                    "blocks": ["有直播或录制，已跳过文件检查"]
                    if protected
                    else ["尚未确认相关任务全部成功"],
                    "candidate_bytes": None if protected else 652000000,
                    "releasable_bytes": 0,
                    "groups": []
                    if protected
                    else [
                        {
                            "run_no": 1,
                            "kind": kind,
                            "count": count,
                            "size_bytes": size,
                            "allocated_bytes": ((size + 4095) // 4096) * 4096,
                            "equivalence": "ARCHIVE" if kind == "MKV" else "UNCHECKED",
                            "reconstruction": "ARCHIVE"
                            if kind == "MKV"
                            else "UNCHECKED",
                        }
                        for kind, count, size in [
                            ("MKV", 64, 319000000),
                            ("TS", 640, 332000000),
                            ("FLV", 2, 320000000),
                        ]
                    ],
                }
            )
        elif path == "/api/v1/live-sessions/" + session_id + "/polls":
            older = bool(parsed.query)
            route.fulfill(
                json={
                    "session_id": session_id,
                    "items": [
                        {
                            "id": session_id,
                            "checked_at": "2026-12-24T00:15:20Z",
                            "duration_ms": 248,
                            "status": "LIVE" if older else "UNKNOWN",
                            "reason": None if older else "LIMITED",
                            "next_at": "2026-12-24T00:15:25Z",
                        }
                    ],
                    "next_cursor": None if older else session_id,
                }
            )
        elif path == content_path + "/live-summary":
            if state["final"]:
                session["analysis_progress"].update(
                    summary_state="PARTIAL" if assembled else "READY",
                    summary_message="详述未完成，按已校验分章汇编。"
                    if assembled
                    else "整场总结已生成。",
                )
                route.fulfill(json=final)
            else:
                route.fulfill(status=204)
        elif path == "/api/v1/stream":
            route.fulfill(status=204)
        elif path == content_path + "/transcript" and "cursor=25" in parsed.query:
            route.fulfill(
                json={
                    "items": [line(25) | {"start_ms": 375000, "end_ms": 390000}],
                    "next_cursor": None,
                }
            )
        elif path in api:
            route.fulfill(json=api[path])
        else:
            errors.append(path)
            route.abort()

    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
    )
    page = context.new_page()
    page.set_default_timeout(8000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    context.route("**/*", intercept)
    page.goto(ORIGIN + live_path)
    diagnostic = page.get_by_role("button", name="录制诊断")
    diagnostic.click()
    dialog = page.get_by_role("dialog", name="录制诊断")
    expect(dialog).to_contain_text("录像双轨 · 已确认 1 处缺失")
    expect(dialog.get_by_role("tab", name="录制过程")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(dialog).to_contain_text("已索引 1 段录像")
    expect(dialog.get_by_text("运行与重连详情")).to_have_count(0)
    expect(dialog.get_by_role("heading", name="各环节状态")).to_be_visible()
    expect(dialog.get_by_text("首片录像登记", exact=True)).to_be_visible()
    assert dialog.evaluate("""el =>
        [...el.querySelectorAll('[role=tabpanel], [data-dialog-section=body]')]
        .every(x => x.scrollWidth <= x.clientWidth)""")
    toggle = dialog.get_by_role("button", name="逐次轮询记录")
    toggle.click()
    detail = dialog.get_by_role("list", name="逐次轮询明细")
    expect(detail).to_contain_text("状态未知 · 平台限频")
    expect(detail).to_contain_text("耗时 248 ms")
    assert detail.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="更早记录").click()
    expect(detail).to_contain_text("直播中")
    dialog.get_by_role("button", name="返回最新").click()
    expect(detail).to_contain_text("平台限频")
    toggle.click()
    dialog.get_by_label("只看异常与恢复").check()
    expect(dialog).to_contain_text("重连后收到媒体")
    expect(dialog).not_to_contain_text("首片录像登记")
    dialog.get_by_role("tab", name="文件与清理").click()
    expect(dialog).to_contain_text("316.6 MiB")
    assert not previews
    dialog.get_by_role("button", name="查看清理预览").press("Enter")
    expect(dialog.get_by_role("alert")).to_contain_text("清理预览读取失败")
    dialog.get_by_role("button", name="重新核对").click()
    expect(dialog).to_contain_text("已跳过文件检查")
    expect(dialog).to_contain_text("未核实")
    dialog.get_by_role("button", name="刷新预览").click()
    files = dialog.get_by_role("list", name="按运行核对文件")
    expect(files).to_contain_text("保留正式录像")
    expect(files).to_contain_text("FLV 原始输入 · 2 份")
    expect(files).to_contain_text("音视频待验证")
    expect(dialog).to_contain_text("621.8 MiB")
    assert previews == ["GET"] * 3
    assert files.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="收起清理预览").click()
    dialog.get_by_text("按运行查看").first.click()
    expect(dialog).to_contain_text("640片")
    dialog.get_by_role("tab", name="文件与清理").press("ArrowRight")
    expect(dialog.get_by_role("tab", name="核验详情")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(dialog).to_contain_text("00:17:49.973–00:18:01.655")
    expect(dialog).to_contain_text("已登记但转写待核验")
    expect(dialog.get_by_text("部分分片待复核")).to_be_visible()
    expect(dialog.get_by_text("时间轴跨度", exact=True)).to_be_visible()
    verify_panel = dialog.get_by_role("tabpanel", name="核验详情")
    assert verify_panel.evaluate("""panel =>
        [panel, ...panel.querySelectorAll('section,dl,dd')].every(
            el => el.scrollWidth <= el.clientWidth + 1 && !el.innerText.includes('NaN')
        ) && panel.parentElement.scrollTop === 0""")
    recording = verify_panel.get_by_role(
        "heading", name="录制结果与核验"
    ).bounding_box()
    audio = verify_panel.get_by_role("heading", name="音频登记与转写").bounding_box()
    assert recording and audio
    if width >= 768:
        assert abs(recording["y"] - audio["y"]) < 1 and recording["x"] < audio["x"]
    else:
        assert recording["y"] < audio["y"] and abs(recording["x"] - audio["x"]) < 1
    expect(dialog).not_to_contain_text("转写失败待处理")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(diagnostic).to_be_focused()
    for label, start in [("看缺口前", 25), ("看恢复后", 30.523)]:
        diagnostic.click()
        dialog.get_by_role("button", name=label).click()
        expect(dialog).to_be_hidden()
        page.wait_for_function(
            """start=>[...document.querySelectorAll('video:not([hidden])')]
            .some(v=>v.readyState>=2 && v.currentTime>=start-0.1 && v.currentTime<start+3)""",
            arg=start,
        )
        page.locator("video:not([hidden])").first.evaluate("v=>v.pause()")
    volume = page.get_by_role("slider", name="音量")
    expect(volume).to_be_visible()
    volume.press("Home")
    expect(volume).to_have_attribute("aria-valuetext", "0%（已静音）")
    volume.press("ArrowRight")
    expect(volume).to_have_value("0.01")
    rail = page.get_by_role("slider", name="会话回放位置")
    rail.hover()
    topic = page.get_by_role("tooltip").get_by_text(timeline["entries"][0]["heading"])
    expect(topic).to_be_visible()
    assert topic.evaluate(
        "el => el.offsetHeight <= parseFloat(getComputedStyle(el).lineHeight) + 1"
    )
    page.get_by_role("button", name="总结", exact=True).click()
    tabs = page.get_by_role("group", name="切换工作区")
    summary_tab = tabs.get_by_role("button", name="总结", exact=True)
    expect(summary_tab).to_have_attribute("aria-description", "等待处理")
    expect(summary_tab.locator("svg")).to_have_count(1)
    expect(summary_tab.locator(".lucide-clock-3")).to_be_visible()
    expect(summary_tab.locator("svg")).to_have_css("width", "16px")
    expect(summary_tab.locator('[class*="animate-spin"]')).to_have_count(0)
    expect(tabs.get_by_role("button", name="时间轴", exact=True)).to_have_attribute(
        "aria-description", "可阅读"
    )
    assert tabs.evaluate("""el => {
        const buttons = Array.from(el.querySelectorAll("button"));
        return buttons.length === 3 && buttons.every(button =>
            button.offsetTop === buttons[0].offsetTop &&
            button.scrollWidth <= button.clientWidth + 1);
    }""")
    waiting = page.get_by_role("region", name="整场总结").get_by_role("status")
    expect(waiting.locator("[data-reading-placeholder]")).to_be_visible()
    expect(waiting.locator("[class*=animate-spin]")).to_have_count(0)
    expect(waiting).to_have_attribute("aria-description", "等待处理")
    expect(waiting).to_have_text(
        session["analysis_progress"]["summary_message"].rstrip("。")
    )
    expect(page.get_by_role("article", name="下播速报")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")

    session["analysis_progress"].update(
        summary_state="PROCESSING",
        summary_message="正在生成详述并汇编发布。",
        task_id="00000000-0000-4000-8000-000000000126",
    )
    processing = page.get_by_role("status").filter(has_text="正在生成详述并汇编发布")
    expect(processing).to_have_text("正在生成详述并汇编发布", timeout=8000)
    expect(processing).to_have_attribute("aria-description", "处理中")
    panel = page.get_by_role("region", name="整场总结")
    assert panel.evaluate(
        "e => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight"
    )
    actions = panel.locator("button, a")
    expect(actions).to_have_count(2)
    assert actions.evaluate_all("""items => items.every(el =>
        getComputedStyle(el).backgroundColor === 'rgba(0, 0, 0, 0)' &&
        el.scrollWidth <= el.clientWidth + 1)""")
    expect(processing.locator("svg")).to_have_count(1)
    expect(processing.locator("[class*=animate-spin]")).to_have_count(0)
    ring = summary_tab.locator('[class*="animate-spin"]')
    expect(ring).to_be_visible(timeout=8000)
    expect(summary_tab).to_have_attribute("aria-description", "处理中")
    expect(summary_tab.locator("svg")).to_have_count(1)
    expect(summary_tab.locator("svg")).to_have_css("width", "16px")
    expect(ring).to_have_css("animation-name", "spin")
    page.emulate_media(reduced_motion="reduce")
    expect(ring).to_be_visible()
    expect(summary_tab.locator('[class*="animate-spin"]')).to_have_css(
        "animation-name", "none"
    )
    page.emulate_media(reduced_motion="no-preference")
    expect(page.get_by_role("link", name="查看任务", exact=True)).to_have_attribute(
        "href", "/tasks?live_session_id=" + session_id + "&kind=live.summary"
    )
    state["final"] = True
    title = "早盘板块、尾盘表现" if assembled else "正式整场总结"
    expect(page.get_by_role("heading", name=title)).to_be_visible(timeout=8000)
    expect(processing).to_have_count(0)
    expect(summary_tab).to_have_attribute("aria-description", "已完成", timeout=8000)
    expect(summary_tab).to_have_text("总结")
    expect(summary_tab.locator("svg")).to_have_count(1)
    expect(summary_tab.locator(".lucide-file-text")).to_be_visible()
    expect(summary_tab.locator("svg")).to_have_css("width", "16px")
    expect(tabs.locator("svg")).to_have_count(3)
    if assembled:
        article = page.get_by_role("region", name="整场总结").get_by_role("article")
        expect(article.get_by_role("listitem")).to_have_text(
            ["留意量能：观察量能变化。", "板块走强。", "冲高回落。"]
        )
        for heading, text in [("早盘板块", "板块走强。"), ("尾盘表现", "冲高回落。")]:
            topic_card = article.get_by_role("heading", level=4, name=heading).locator(
                ".."
            )
            expect(topic_card.get_by_role("listitem")).to_have_text([text])
        expect(article).not_to_contain_text("早盘回顾")
        expect(article.locator("details")).to_have_count(0)
        expect(page.get_by_text("下播分章汇编")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    expect(page.get_by_role("article", name="下播速报")).to_have_count(0)
    if width == 390:
        # 在真实滚动容器内检查命中元素。仅检查可见性会遗漏被吸顶栏覆盖的搜索框。
        transcript = content_path + "/transcript"
        empty = api[transcript]
        api[transcript] = {
            "items": [
                line(i) | {"start_ms": i * 15000, "end_ms": (i + 1) * 15000}
                for i in range(25)
            ],
            "next_cursor": "25",
        }
        page.reload()
        for w, h in [(320, 640), (820, 920)]:
            page.set_viewport_size({"width": w, "height": h})
            for name in ("逐字稿", "总结", "时间轴"):
                tabs.get_by_role("button", name=name, exact=True).click()
                search = page.get_by_role("searchbox", name="搜索整场" + name)
                expect(search).to_be_visible()
                page.evaluate("""() => {
                  const ws = document.querySelector('[data-workspace-scroll]');
                  ws.scrollTop = ws.scrollHeight;
                }""")
                hit = """el => {
                  const r = el.getBoundingClientRect();
                  return el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
                }"""
                page.wait_for_function(hit, arg=search.element_handle())
                if name == "逐字稿":
                    more = page.get_by_role("button", name="加载更多逐字稿")
                    expect(more).to_be_visible()
                    assert more.evaluate(hit)
                    assert more.evaluate("""el =>
                      document.querySelector('[aria-label="逐字稿分片"]').getBoundingClientRect().bottom
                      <= el.getBoundingClientRect().top""")
                    expect(page.get_by_text("说话人", exact=True)).to_have_count(0)
                else:
                    search.fill("无此检索结果")
                    expect(page.get_by_text("没有找到匹配的内容")).to_be_visible()
                    expect(page.get_by_role("button", name="下一处匹配")).to_have_count(
                        0
                    )
                    expect(page.get_by_text("0 / 0", exact=True)).to_have_count(0)
                    search.press("Escape")
        tabs.get_by_role("button", name="逐字稿", exact=True).click()
        page.get_by_role("button", name="加载更多逐字稿").click()
        expect(page.get_by_text("离线分片 25", exact=False)).to_have_count(1)
        api[transcript] = empty
        page.set_viewport_size({"width": width, "height": height})
    # 复用同场夹具，确认另外两个空页签只有一个进度提示，任务链接按实际阶段筛选。
    api[content_path + "/timeline"] = {**timeline, "entries": []}
    session["stage_health"] = [
        {
            "kind": kind,
            "stage": kind,
            "running": 1,
            "pending": 0,
            "failures": 0,
            "unrecovered_failures": 0,
            "reconciling": 0,
            "retries": 0,
            "last_at": session["ended_at"],
            "last_error": None,
            "last_task_id": session_id,
            "state": "RUNNING",
            "issues": [],
        }
        for kind in ("live_segment.asr", "live.topics")
    ]
    page.reload()
    for name, region, title, kind in [
        ("逐字稿", "逐字稿", "正在转写音频", "live_segment.asr"),
        ("时间轴", "主题时间轴", "正在整理主题", "live.topics"),
    ]:
        tab = tabs.get_by_role("button", name=name, exact=True)
        tab.click()
        panel = page.get_by_role("region", name=region)
        expect(tab.locator('[class*="animate-spin"]')).to_have_count(1)
        expect(panel.locator('[class*="animate-spin"]')).to_have_count(0)
        expect(
            panel.get_by_role("status").filter(has=page.get_by_role("heading"))
        ).to_have_text(title)
        expect(panel.get_by_role("link", name="查看任务")).to_have_attribute(
            "href", "/tasks?live_session_id=" + session_id + "&kind=" + kind
        )
        assert panel.evaluate("e => e.scrollWidth <= e.clientWidth")
    assert not errors, errors
    context.close()
    print(width, "音量、主题换行、等待与运行提示、减少动态效果、正式稿替换通过")


if __name__ == "__main__":
    require_local_browser()
    bundle = Path(sys.argv[1]).resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [(390, 844), (1440, 900)]:
                verify(browser, bundle, width, height)
        finally:
            browser.close()
