"""本地 Chromium 实测工作台跨页阅读。所有响应由测试拦截，无服务器。"""

import json
import os
import subprocess
import sys
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Locator, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://lookup.invalid"


def key(index: int) -> str:
    return str(UUID(int=index, version=4))


def line(index: int) -> dict[str, object]:
    return {
        "id": key(100 + index),
        "anchor_id": key(200 + index),
        "raw_version_id": key(300 + index),
        "corrected_version_id": key(600 + index),
        "part_no": 1,
        "sequence_no": index,
        "start_ms": index * 1000,
        "end_ms": index * 1000 + 1000,
        "precision": "SEGMENT",
        "text": f"离线分片 {index}"
        + (
            (
                " 本段用于核对连续阅读和真实播放位置的合成文稿内容"
                "组内保留不同分片完整文字以验证滚动跟随和分页恢复"
            )
            * 2
            if index not in (0, 3, 7, 51)
            else ""
        ),
    }


def verify(
    browser: Browser,
    bundle: Path,
    stop: bool,
    width: int,
    height: int,
    clip: Path | None = None,
    empty_documents: bool = False,
    check_background: bool = False,
    check_reference: bool = False,
    check_resume: bool = False,
    check_continuous: bool = False,
    check_captions: bool = False,
    check_editions: bool = False,
    check_preview: bool = False,
    check_modes: bool = False,
    live_sample: bool = False,
    history_sample: bool = False,
) -> None:
    mobile = width < 1024
    context = browser.new_context(
        service_workers="block",
        viewport={"width": width, "height": height},
        is_mobile=mobile,
        has_touch=mobile,
    )

    def activate(element: Locator) -> None:
        if mobile:
            element.tap()
        else:
            element.click()

    def check_width() -> None:
        size = page.evaluate("""() => [innerWidth, document.documentElement.scrollWidth,
            ...Array.from(document.querySelectorAll('main, section, [aria-label="逐字稿分片"]'),
            node => node.scrollWidth - node.clientWidth)]""")
        assert size[0] == width, size
        assert size[1] <= width, size
        assert max(size[2:]) <= 1, size

    # 只验证拒绝写入时的手动复制，不接触本机剪贴板。
    context.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
        value: {writeText: () => Promise.reject(new Error('denied'))}
    })""")
    # 工具栏简化后仍兼容用户之前保存的排版偏好。
    context.add_init_script("localStorage.setItem('finintel.live.size', '18')")
    page = context.new_page()
    page.set_default_timeout(5000)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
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
    session = {
        "id": key(1),
        "content_id": key(2),
        "creator_id": key(3),
        "platform": "bilibili",
        "platform_state": "LIVE",
        "session_state": "ACTIVE",
        "recording_state": "RECORDING",
        "ai_state": "RUNNING",
        "started_at": None,
        "ended_at": None,
        "recorded_ms": 90000,
        "lag_ms": None,
        "revision": 1,
        "detected_at": "2026-12-17T00:00:00Z",
    }
    entry = {
        "entry_key": key(4),
        "position": 0,
        "heading": "跨页主题",
        "summary": "合成测试",
        "state": "OPEN",
        "part_no": 1,
        "start_ms": 7000 if clip else (50000 if check_reference else 51000),
        "end_ms": 9000 if clip else 52000,
        "anchor_ids": [key(207 if clip else 251)],
    }
    content = f"/api/v1/contents/{key(2)}"
    api = {
        "/api/v1/live-monitors": {"items": []},
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        f"/api/v1/live-sessions/{key(1)}": session,
        f"/api/v1/live-sessions/{key(1)}/playback": {"session_id": key(1), "items": []},
        content + "/timeline": {
            "content_id": key(2),
            "version_id": key(5),
            "entries": [entry],
            "missing_ranges": [],
        },
        **CONFIG_STATUS_API,
    }
    if check_reference:
        session.update(
            platform_state="OFFLINE",
            session_state="CLOSED",
            recording_state="STOPPED",
            ai_state="SUCCEEDED",
            ended_at="2026-12-17T00:02:00Z",
        )
        block = {"heading": "核心摘要", "text": "只看要点。", "anchor_ids": [key(201)]}
        api[content + "/live-summary"] = {
            "session_id": key(1),
            "content_id": key(2),
            "title": "合成总结",
            "version": "a" * 64,
            "brief": block,
            "sections": [
                {
                    **block,
                    "heading": "结论｜预期",
                    "text": "如果条件改变，判断也会改变。",
                },
                {**block, "heading": "逐字稿原文", "text": "不应展示的原句。" * 200},
            ],
            "partial": True,
            "simulated": True,
            "citations": [],
            "gaps": [],
            "limitations": [],
            "transcribed_bps": 10000,
            "task_id": None,
        }
    playback = f"/api/v1/live-sessions/{key(1)}/playback"
    if clip:
        api[playback] = {
            "session_id": key(1),
            "items": [
                {"kind": "VIDEO", "segment_id": key(10), "start_ms": 0, "end_ms": 2000},
                {
                    "kind": "VIDEO",
                    "segment_id": key(11),
                    "start_ms": 2000,
                    "end_ms": 4000,
                },
                {
                    "kind": "GAP",
                    "gap_cause": "DISCONNECT",
                    # 仅两种播放模式的专项样本有确定边界，保留其余旧样本的缺精度覆盖。
                    **(
                        {"gap_precision": "PTS"}
                        if not empty_documents and not check_background
                        else {}
                    ),
                    "segment_id": None,
                    "start_ms": 4000,
                    "end_ms": 7000,
                },
                {
                    "kind": "VIDEO",
                    "segment_id": key(12),
                    "start_ms": 7000,
                    "end_ms": 9000,
                },
            ],
        }
    if live_sample:
        api[playback] = {
            "session_id": key(1),
            "items": [],
            "live": {"run_id": key(4), "start_ms": 0, "end_ms": 30000},
        }
    if history_sample:
        api[playback] = {
            "session_id": key(1),
            "items": [],
            "live": {"run_id": key(4), "start_ms": 35000, "end_ms": 65000},
            "history": [{"run_id": key(5), "start_ms": 0, "end_ms": 30000}],
            "media_gap_pending": True,
        }
    history_parts = []
    calls: list[int] = []
    pending: list[Route] = []
    streams: list[Route] = []
    held_media: list[tuple[Route, int, bytes, dict[str, str]]] = []
    hold_media = False
    rebuilt = False
    removed: str | None = None

    def respond(route: Route, n: int) -> None:
        items = [line(i) for i in range(n, n + 25)]
        items = [item for item in items if item["id"] != removed]
        if check_captions and n == 0:
            query = parse_qs(urlsplit(route.request.url).query)
            if query.get("include_raw") != ["true"]:
                errors.append("双行字幕未请求原稿")
                route.fulfill(json={"items": [], "next_cursor": None})
                return
        if check_modes and n == 0:
            items[0]["text"] = (
                "打开更多播放选项时，双行字幕仍应完整可见，不能被弹出的控件遮挡。"
            )
        if check_preview and n == 0:
            items[0]["text"] = (
                "竖屏回放时核对两行字幕，拖动进度条预览对应的时间、主题和原始画面。"
            )
        if check_editions and n == 0:
            items[0].update(
                corrected_version_id=key(502),
                raw_text="财静观察华兴。",
                text="财经观察华兴。",
                correction_evidence={
                    "source": "model",
                    "edits": [
                        {
                            "start": 0,
                            "end": 2,
                            "original": "财静",
                            "replacement": "财经",
                            "reason": "财经术语同音误识",
                            "kind": "term",
                            "attention": False,
                        }
                    ],
                    "uncertain_terms": [
                        {
                            "text": "华兴",
                            "reason": "公司简称待确认",
                            "candidates": ["华星", "华新"],
                            "attention": True,
                        }
                    ],
                },
            )
        if check_captions and n == 0:
            # 同一分片各一整句，不用合成的逐字时间戳假定校对前后的对应关系。
            original = {**line(0), "text": "样本原文"}
            items = [
                {
                    **original,
                    "corrected_version_id": key(501),
                    "raw_text": original["text"],
                    "text": "样本校对",
                }
            ]
        if rebuilt and n == 0:
            items[0]["text"] = "快照补回的校对稿\n" * 6
            items[0]["corrected_version_id"] = key(500)
        route.fulfill(
            json={
                "items": items,
                "next_cursor": None
                if check_editions or check_captions or (clip and n >= 50)
                else str(n + 25),
            }
        )

    saved: dict[int, dict[str, object]] = {}
    revision = 0

    def intercept(route: Route) -> None:
        nonlocal revision
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if (
            parsed.netloc == "lookup.invalid"
            and path == f"/api/v1/live-sessions/{key(1)}/bookmarks"
        ):
            if route.request.method == "PUT" and check_modes:
                assert (
                    route.request.headers.get("x-csrf-token")
                    == fixtures["sessionFixture"]["csrf_token"]
                )
                if route.request.headers.get("if-match") != f'"bookmarks-{revision}"':
                    route.fulfill(status=412)
                    return
                change = route.request.post_data_json
                for ms in change["times"]:
                    if change["action"] == "remove":
                        saved.pop(ms // 1000)
                    elif change["action"] == "note":
                        saved[ms // 1000]["note"] = change["note"]
                    else:
                        saved.setdefault(ms // 1000, {"ms": ms, "note": ""})
                revision += 1
            elif route.request.method != "GET":
                errors.append("非预期收藏写入")
                route.abort()
                return
            route.fulfill(
                json={"revision": revision, "items": [saved[k] for k in sorted(saved)]}
            )
        elif parsed.netloc != "lookup.invalid" or route.request.method != "GET":
            errors.append("非预期请求")
            route.abort()
        elif path == f"/live/{key(1)}":
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif (
            history_sample
            and clip
            and path.startswith(
                playback.removesuffix("/playback") + "/hls/" + key(5) + "/"
            )
        ):
            assert parsed.query == "history_start_ms=0"
            part = clip.parent / Path(path).name
            if part.suffix == ".m3u8":
                body = (
                    part.read_text()
                    .replace("TYPE:EVENT", "TYPE:VOD")
                    .replace(".ts\n", ".ts?history_start_ms=0\n")
                )
                route.fulfill(
                    body=body + "#EXT-X-ENDLIST\n",
                    content_type="application/vnd.apple.mpegurl",
                )
            else:
                history_parts.append(part.name)
                route.fulfill(body=part.read_bytes(), content_type="video/mp2t")
        elif (
            live_sample
            and clip
            and path.startswith(
                playback.removesuffix("/playback") + "/hls/" + key(4) + "/"
            )
        ):
            part = clip.parent / Path(path).name
            if parsed.query == "audio_only=true":
                part = clip.parent / "audio" / Path(path).name
            route.fulfill(
                body=part.read_bytes(),
                content_type="application/vnd.apple.mpegurl"
                if part.suffix == ".m3u8"
                else "video/mp2t",
            )
        elif clip and path.startswith(
            playback.removesuffix("/playback") + "/archive-hls/"
        ):
            route.fulfill(status=404)
        elif clip and path in {playback + "/" + key(n) for n in (10, 11, 12)}:
            audio = parsed.query == "audio_only=true"
            data = (clip.with_name("audio.mp4") if audio else clip).read_bytes()
            interval = route.request.headers.get("range")
            headers = {"Accept-Ranges": "bytes"}
            if interval:
                left, right = interval.removeprefix("bytes=").split("-")
                first, last = int(left), min(int(right or len(data) - 1), len(data) - 1)
                headers["Content-Range"] = f"bytes {first}-{last}/{len(data)}"
                data = data[first : last + 1]
            status = 206 if interval else 200
            if hold_media and path == playback + "/" + key(12):
                held_media.append((route, status, data, headers))
            else:
                route.fulfill(
                    status=status,
                    body=data,
                    headers=headers,
                    content_type="audio/mp4" if audio else "video/mp4",
                )
        elif empty_documents and path == content + "/timeline":
            route.fulfill(status=204)
        elif empty_documents and path == content + "/transcript":
            route.fulfill(json={"items": [], "next_cursor": None})
        elif path in api:
            route.fulfill(json=api[path])
        elif path == "/api/v1/stream":
            if stop or check_reference or check_resume or removed is not None:
                route.fulfill(status=204)
            else:
                streams.append(route)
        elif path == content + "/transcript":
            n = int(parse_qs(parsed.query).get("cursor", ["0"])[0])
            calls.append(n)
            if stop and not clip and n == 50:
                pending.append(route)
            else:
                respond(route, n)
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    page.goto(f"{ORIGIN}/live/{key(1)}")
    if check_resume:
        tabs = page.get_by_role("group", name="切换工作区")
        activate(tabs.get_by_role("button", name="逐字稿", exact=True))
        pane = page.get_by_label("逐字稿分片", exact=True)
        more = page.get_by_role("button", name="加载更多逐字稿")
        target = pane.locator(f'article[data-source-segment-ids~="{key(155)}"]').first
        for n in (25, 50):
            with page.expect_request(f"**/transcript?*cursor={n}*"):
                activate(more)
            expect(pane.get_by_text(f"离线分片 {n} ")).to_be_attached()
        target.evaluate("""node => {
          const pane = node.closest('[aria-label="逐字稿分片"]');
          pane.scrollTop += node.getBoundingClientRect().top - pane.getBoundingClientRect().top + 42
        }""")
        expect(target).to_be_in_viewport()
        page.wait_for_function(
            """() => {
              const view = JSON.parse(localStorage.getItem("finintel-layout-v1") ?? "null")
                ?.state?.viewStates?.[location.pathname]?.values;
              return JSON.parse(view?.["live.reading.transcriptScroll"] || "0") > 800
                && !!JSON.parse(view?.["live.reading.transcriptAnchor"] || "null")?.source;
            }"""
        )
        offset = """node => node.getBoundingClientRect().top -
            node.closest('[aria-label="逐字稿分片"]').getBoundingClientRect().top"""
        # 保存的是首个可见原分片，重排后其余句子可能重新换行。
        first = pane.evaluate("""p => Array.from(p.querySelectorAll("article")).find(
            row => row.getBoundingClientRect().bottom > p.getBoundingClientRect().top
        )?.dataset.sourceSegmentIds.split(' ')[0]""")
        assert first in {key(i) for i in range(150, 156)}, first
        anchor = pane.locator(f'article[data-source-segment-ids~="{first}"]').first
        before = anchor.evaluate(offset)
        # 清空内存缓存，前文增加六行，验证按分片续读，不靠旧滚动高度。
        rebuilt = True
        page.reload()
        expect(target).to_be_attached()
        expect(target).to_be_in_viewport()
        after = anchor.evaluate(offset)
        assert abs(after - before) <= 1, (before, after)
        assert calls == [0, 25, 50] * 2, calls
        assert not errors, errors
        check_width()
        context.close()
        print(width, "重载后按原分片跨三页恢复位置通过")
        return
    if check_reference:
        # 主引用在第 3 页，阅读主题不应触发追读。
        tabs = page.get_by_role("group", name="切换工作区")
        activate(tabs.get_by_role("button", name="时间轴", exact=True))
        region = page.get_by_role("region", name="主题时间轴")
        searchbox = region.get_by_role("searchbox", name="搜索整场时间轴")
        searchbox.fill("合成")
        reference = region.get_by_role("button", name="查看关联逐字稿", exact=True)
        expect(reference).to_have_count(0)
        expect(region.get_by_text("未保留关联逐字稿")).to_have_count(0)
        expect(page.get_by_label("逐字稿分片", exact=True)).to_be_hidden()
        expect(searchbox).to_have_value("合成")
        activate(tabs.get_by_role("button", name="总结", exact=True))
        summary = page.get_by_role("region", name="整场总结")
        expect(summary).to_contain_text("只看要点。")
        expect(summary).to_contain_text("如果条件改变，判断也会改变。")
        expect(summary).not_to_contain_text("不应展示的原句")
        expect(summary.locator("details")).to_have_count(0)
        expect(summary.get_by_role("button", name="查看原稿")).to_have_count(0)
        assert calls == [0], calls
        check_width()
        assert not errors, errors
        context.close()
        print(width, "总结排除整段原文，时间轴独立搜索，无跨页追读或跳稿入口")
        return
    if clip:
        video = page.get_by_label("录像播放器")
        media = page.get_by_role("region", name="媒体回放")
        more = media.get_by_role("button", name="更多播放选项")
        options = media.get_by_role("dialog", name="播放选项")
        tabs = page.get_by_role("group", name="切换工作区")
        expect(page.get_by_role("region", name="AI 问答")).to_have_count(0)
        expect(video).to_be_visible()
        if live_sample:
            # 直播窗口与已封存 MP4 分别验收。原生 HLS 能力探测阳性也未必能回看早期位置。
            page.wait_for_function(
                """() => {
                const v=document.querySelector("video:not([hidden])");
                return v?.readyState>=2 && !v.paused;
            }""",
                timeout=12000,
            )
            if history_sample:
                rail = media.get_by_role("slider", name="会话回放位置")
                rail.fill("8500")
                page.wait_for_function(
                    """() => {
                    const v=document.querySelector("video:not([hidden])");
                    return v?.readyState>=2 && v.videoWidth>0 && !v.seeking &&
                      v.currentTime>=8.4 && v.currentTime<11;
                    }""",
                    timeout=12000,
                )
                assert history_parts and not errors, errors
                activate(media.get_by_role("button", name="返回直播", exact=True))
                page.wait_for_function(
                    """() => {
                    const v=document.querySelector("video:not([hidden])");
                    return v?.readyState>=2 && v.videoWidth>0 && !v.paused && v.currentTime>12;
                    }""",
                    timeout=12000,
                )
                assert not errors, errors
                context.close()
                print(width, "续录期间旧窗口 HLS 解码定位和返回直播通过")
                return
            activate(media.get_by_role("button", name="纯音频", exact=True))
            page.wait_for_function(
                """() => {
              const v = document.querySelector("video:not([hidden])");
              return v?.readyState>=2 && v.videoWidth===0 && !v.paused && v.currentTime>9;
            }""",
                timeout=12000,
            )
            activate(media.get_by_role("button", name="恢复视频"))
            page.wait_for_function(
                """() => {
              const v = document.querySelector("video:not([hidden])");
              return v?.readyState>=2 && v.videoWidth>0 && !v.paused && v.currentTime>9;
            }""",
                timeout=12000,
            )
            original = video.element_handle()
            rail = media.get_by_role("slider", name="会话回放位置")
            box = rail.bounding_box()
            assert box and original
            y = box["y"] + box["height"] / 2
            page.mouse.move(box["x"] + box["width"] - 7, y)
            page.mouse.down()
            page.mouse.move(box["x"] + 7 + (box["width"] - 14) * 7.5 / 30, y, steps=4)
            tooltip = media.get_by_role("tooltip")
            expect(tooltip).to_contain_text("跨页主题")
            expect(tooltip).to_contain_text("00:00:07")
            expect(tooltip.locator("canvas")).to_be_visible()
            assert original.evaluate("v=>v.isConnected && !v.paused && v.currentTime>9")
            page.mouse.up()
            assert not errors, errors
            context.close()
            print(width, "合成 HLS 直播拖动目标帧解码通过，原播放保留")
            return
        if check_modes:
            ready = """()=>{const v=document.querySelector('video:not([hidden])');
              return v?.readyState>=2 && !v.seeking}"""
            page.wait_for_function(ready)
            original = video.element_handle()
            assert original
            # 同片往返不能重挂播放器、额外请求录像或丢失暂停意图。
            requests: list[str] = []
            page.on(
                "request",
                lambda request: (
                    requests.append(request.url)
                    if "/playback/" in request.url
                    else None
                ),
            )
            rail = media.get_by_role("slider", name="会话回放位置")
            for target in (350, 1250, 650, 1450, 300, 1000, 420, 0):
                rail.fill(str(target))
                page.wait_for_function(
                    """ms => {
                      const v = document.querySelector("video:not([hidden])");
                      return v?.readyState >= 2 && v.paused && !v.seeking &&
                        Math.abs(v.currentTime * 1000 - ms) <= 1;
                    }""",
                    arg=target,
                )
                expect(rail).to_have_value(str(target))
                assert original.evaluate("v=>v.isConnected")
            activate(tabs.get_by_role("button", name="逐字稿", exact=True))
            pane = page.get_by_label("逐字稿分片", exact=True)
            for ms, text in [(1000, "离线分片 1"), (0, "双行字幕")]:
                row = pane.locator(f'[data-source="{ms}"]').first
                activate(row)
                expect(row).to_have_attribute("data-playing-transcript", "true")
                expect(media.get_by_role("note", name="视频字幕")).to_contain_text(text)
                expect(rail).to_have_value(str(ms))
                page.wait_for_function(ready)
                assert original.evaluate(
                    "(v,t)=>v.isConnected && v.paused && Math.abs(v.currentTime*1000-t)<=1",
                    ms,
                )
            assert not requests, requests
            print(
                width,
                "同片八次定位与两次点句复用播放器，额外录像请求为零，播放时钟误差不超过 1 毫秒",
            )
            before = media.bounding_box()
            assert media.locator(".player-actions").evaluate(
                "n=>n.scrollWidth<=n.clientWidth+1"
            )
            expect(
                media.get_by_role("button", name="剧场模式", exact=True)
            ).to_have_count(0)
            expect(media.get_by_role("button", name="允许后台播放")).to_have_count(0)
            bookmark_button = media.get_by_role("button", name="重点收藏", exact=True)
            assert bookmark_button.evaluate("""el => {
                const rect = el.getBoundingClientRect();
                return rect.width === rect.height && rect.width >= 36 &&
                    parseFloat(getComputedStyle(el).borderRadius) >= rect.width / 2;
            }""")
            if not mobile and (output := os.environ.get("FININTEL_UI_SCREENSHOTS")):
                bookmark_button.hover()
                media.locator(".player-actions").screenshot(
                    path=Path(output) / "bookmark-actions.png", animations="disabled"
                )
            activate(more)
            expect(options).to_be_visible()
            subtitle = media.get_by_role("note", name="视频字幕")
            expect(subtitle).to_contain_text("双行字幕")

            def check_options(side: str) -> None:
                expect(options).to_have_attribute("data-side", side)
                frame_box = media.locator(".player-frame").bounding_box()
                panel_box = options.bounding_box()
                caption_box = subtitle.bounding_box()
                assert frame_box and panel_box and caption_box
                assert panel_box["y"] + panel_box["height"] + 4 <= caption_box["y"], (
                    "更多播放选项遮挡字幕"
                )
                assert (
                    frame_box["x"] <= panel_box["x"]
                    and panel_box["x"] + panel_box["width"]
                    <= frame_box["x"] + frame_box["width"]
                    and frame_box["y"] <= panel_box["y"]
                    and caption_box["y"] + caption_box["height"]
                    <= frame_box["y"] + frame_box["height"]
                ), "播放选项或字幕超出画面"
                assert options.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                assert subtitle.evaluate(
                    "el => el.clientHeight >= 2 * parseFloat(getComputedStyle(el).lineHeight)"
                ), "必须保留双行字幕"

            if mobile:
                # 同宽不同高，菜单打开期间随可用空间改变方向。
                check_options("left")
                page.set_viewport_size({"width": width, "height": 844})
                check_options("bottom")
                page.set_viewport_size({"width": width, "height": height})
                check_options("left")
            else:
                check_options("bottom")
            activate(options.get_by_role("button", name="剧场模式", exact=True))
            expect(options).to_have_count(0)
            expect(tabs).to_be_hidden()
            assert media.bounding_box()["height"] > before["height"]
            assert original.evaluate("v=>v.isConnected")
            activate(more)
            expect(options.get_by_role("button", name="退出剧场模式")).to_be_visible()
            page.keyboard.press("Escape")
            expect(options).to_have_count(0)
            expect(tabs).to_be_hidden()
            page.keyboard.press("Escape")
            expect(tabs).to_be_visible()
            assert media.bounding_box()["width"] == before["width"]
            if not mobile:
                activate(media.get_by_role("button", name="播放", exact=True))
                page.wait_for_function("""() => {
                    const v = document.querySelector('video[aria-label="录像播放器"]');
                    return v && !v.paused && v.currentTime > 0;
                }""")
                page.mouse.move(1, 1)
                controls = media.locator(".player-controls")
                actions = media.locator(".player-actions")
                expect(controls).to_have_css("opacity", "0", timeout=1500)
                expect(actions).to_have_css("opacity", "0", timeout=1500)
                # 鼠标仍在播放器外。定位后再次起播不能唤醒两排控件。
                video.evaluate("""v => {
                    v.addEventListener('playing', () => requestAnimationFrame(() =>
                        requestAnimationFrame(() => {v.dataset.resumed = '1'})
                    ), {once: true});
                    v.currentTime = 0.35;
                }""")
                expect(video).to_have_attribute("data-resumed", "1")
                expect(controls).to_have_css("opacity", "0", timeout=1500)
                expect(actions).to_have_css("opacity", "0", timeout=1500)
                media.locator(".player-frame").hover()
                expect(controls).to_have_css("opacity", "1")
                expect(actions).to_have_css("opacity", "1")
                activate(media.get_by_role("button", name="暂停", exact=True))
            video.evaluate("v=>{v.pause(); v.currentTime=0.8}")
            page.wait_for_function(ready)
            activate(media.get_by_role("button", name="收藏当前重点"))
            expect(media.locator("[data-bookmark]")).to_have_count(1)
            activate(media.get_by_role("button", name="纯音频", exact=True))
            page.wait_for_function(ready)
            assert video.evaluate("""v=>v.src.endsWith('?audio_only=true') && v.videoWidth===0
                && v.paused && Math.abs(v.currentTime-0.8)<0.08""")
            expect(media.get_by_role("button", name="全屏", exact=True)).to_have_count(
                0
            )
            assert media.bounding_box()["height"] < before["height"]
            expect(tabs).to_be_visible()
            activate(more)
            audio_options = page.get_by_role("dialog", name="播放选项")
            expect(
                audio_options.get_by_role("button", name="允许后台播放")
            ).to_be_visible()
            expect(audio_options.get_by_role("button", name="画中画")).to_have_count(0)
            expect(audio_options.get_by_role("button", name="剧场模式")).to_have_count(
                0
            )
            activate(more)
            activate(media.get_by_role("button", name="恢复视频"))
            page.wait_for_function(ready)
            assert video.evaluate(
                "v=>v.videoWidth>0 && v.paused && Math.abs(v.currentTime-0.8)<0.08"
            )
            activate(bookmark_button)
            panel = page.get_by_role("dialog", name="本场重点收藏")
            activate(panel.get_by_role("button", name="编辑备注 00:00:00"))
            panel.get_by_role("textbox").fill("关注经营现金流")
            activate(panel.get_by_role("button", name="保存备注"))
            expect(panel.get_by_text("关注经营现金流")).to_be_visible()
            # 新浏览器没有共享存储，旧版本遗留的同秒时间不能覆盖备注。
            second = browser.new_context(service_workers="block")
            second.route("**/*", intercept)
            second.add_init_script(
                f"localStorage.setItem('finintel.live.bookmarks.{key(1)}','[833]')"
            )
            peer = second.new_page()
            peer.set_default_timeout(8000)
            peer.goto(page.url)
            peer.get_by_role("button", name="重点收藏", exact=True).click()
            expect(peer.get_by_text("关注经营现金流")).to_be_visible()
            expect(peer.locator("[data-bookmark]")).to_have_count(1)
            peer.get_by_role("button", name="编辑备注 00:00:00").click()
            peer.get_by_role("textbox", name="重点备注", exact=False).fill(
                "核对存货变化"
            )
            peer.get_by_role("button", name="保存备注").click()
            expect(peer.get_by_text("核对存货变化")).to_be_visible()
            second.close()
            activate(panel.get_by_role("button", name="刷新收藏"))
            expect(panel.get_by_text("核对存货变化")).to_be_visible()
            expect(
                panel.get_by_role("button", name="设为 A 点 00:00:00")
            ).to_have_count(0)
            expect(panel.get_by_text("同步中")).to_have_count(0)
            activate(panel.get_by_role("button", name="A-B 循环"))
            activate(panel.get_by_role("button", name="设为 A 点 00:00:00"))
            video.evaluate("v=>v.currentTime=1.6")
            page.wait_for_function(ready)
            activate(bookmark_button)
            activate(panel.get_by_role("button", name="设当前为 B 点"))
            expect(panel.get_by_role("button", name="退出循环")).to_be_visible()
            page.keyboard.press("Escape")
            page.wait_for_function(
                """()=>{const v=document.querySelector('video:not([hidden])');
               if(!v||v.paused||v.seeking)return false;
               if(window.lastTime>1.25 && v.currentTime<1.15)window.wraps=(window.wraps||0)+1;
               window.lastTime=v.currentTime;
               return window.wraps>=2;
            }""",
                timeout=10000,
            )
            video.evaluate("v=>v.pause()")
            activate(bookmark_button)
            activate(panel.get_by_role("button", name="退出循环"))
            expect(media.locator("[data-loop-range]")).to_have_count(0)
            page.reload()
            page.wait_for_function(ready)
            activate(media.get_by_role("button", name="重点收藏", exact=True))
            panel = page.get_by_role("dialog", name="本场重点收藏")
            activate(panel.get_by_role("button", name="00:00:00", exact=False).first)
            page.wait_for_function("""()=>{const v=document.querySelector('video:not([hidden])');
               return v && !v.paused && v.currentTime>=0.75}""")
            video.evaluate("v=>v.pause()")
            activate(media.get_by_role("button", name="重点收藏", exact=True))
            activate(panel.get_by_role("button", name="移除重点", exact=False))
            expect(media.locator("[data-bookmark]")).to_have_count(0)
            assert not errors, errors
            context.close()
            print(
                width,
                "剧场、纯音频、双浏览器同步和备注、A-B 两次回绕、刷新定位及移除通过",
            )
            return
        if check_preview:
            caption = media.get_by_role("note", name="视频字幕")
            expect(caption).to_contain_text("竖屏回放")
            page.wait_for_function("""() => {
                const v = document.querySelector('video[aria-label="录像播放器"]');
                return v?.readyState >= 2 && v.videoHeight > v.videoWidth && !v.seeking;
            }""")
            media.scroll_into_view_if_needed()
            rail = media.get_by_role("slider", name="会话回放位置")
            box = rail.bounding_box()
            assert box

            def point(second: float) -> tuple[float, float]:
                return (
                    box["x"] + 7 + (box["width"] - 14) * second / 9,
                    box["y"] + box["height"] / 2,
                )

            original = video.element_handle()
            assert original
            page.mouse.move(*point(7.6))
            preview = media.get_by_role("tooltip")
            expect(preview).to_contain_text("预览 00:00:07")
            expect(preview).to_contain_text("跨页主题")
            assert preview.bounding_box()["y"] >= video.bounding_box()["y"]
            assert (
                preview.bounding_box()["y"] + preview.bounding_box()["height"]
                <= caption.bounding_box()["y"]
            )
            expect(preview).to_have_count(0, timeout=4500)
            expect(more).to_be_visible()
            expect(caption).to_contain_text("竖屏回放")
            assert original.evaluate("v => v.paused && v.currentTime === 0")
            if "--hover-only" in sys.argv:
                assert not errors, errors
                context.close()
                print(width, "预览标识、字幕避让、自动收起和播放位置通过")
                return
            preview_height = height
            if width == 320 and height == 640:
                # 矮屏为阅读区保留 17rem，仍按竖屏比例显示，增高后再验证常规下限。
                short = video.bounding_box()
                assert short and short["width"] * 9 / 16 < short["height"] < 240
                assert video.evaluate("""v => {
                    const frame = v.closest('.player-frame');
                    const style = getComputedStyle(frame);
                    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
                    const space = parseFloat(style.getPropertyValue('--reading-space'));
                    const header = parseFloat(style.getPropertyValue('--detail-height'));
                    return v.videoHeight > v.videoWidth && style.aspectRatio === '3 / 4'
                        && Math.abs(frame.clientHeight - Math.max(12 * rem, space - header - 17 * rem)) <= 1;
                }""")
                preview_height = 844
                page.set_viewport_size({"width": width, "height": preview_height})
                page.wait_for_function(
                    "document.querySelector('.player-frame').clientHeight > 240"
                )
            frame = video.bounding_box()
            assert frame and frame["height"] > max(240, frame["width"] * 9 / 16)
            assert frame["height"] <= preview_height * (0.44 if mobile else 0.68) + 1
            if preview_height != height:
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_function(
                    "h => Math.abs(document.querySelector('.player-frame').clientHeight - h) <= 1",
                    arg=short["height"],
                )
            settings = more
            activate(settings)
            panel = options
            expect(panel).to_be_visible()
            panel_box = panel.bounding_box()
            assert (
                panel_box
                and panel_box["y"] + panel_box["height"] <= caption.bounding_box()["y"]
            )
            activate(settings)
            box = rail.bounding_box()
            assert box
            page.mouse.move(*point(0))
            page.mouse.down()
            page.mouse.move(*point(7.6), steps=5)
            tooltip = media.get_by_role("tooltip")
            expect(tooltip).to_contain_text("跨页主题")
            expect(tooltip).to_contain_text("00:00:07")
            image = tooltip.locator("canvas")
            expect(image).to_be_visible()
            assert image.evaluate("""node => node.getContext('2d')
                .getImageData(0,0,node.width,node.height).data.some((n,i)=> i%4!==3 && n>50)""")
            # 打开浮层或滚动定位后，使用拖动时的实际画面位置。
            frame = video.bounding_box()
            tip = tooltip.bounding_box()
            assert (
                frame
                and tip
                and tip["y"] >= frame["y"]
                and tip["y"] + tip["height"] <= caption.bounding_box()["y"]
            )
            assert original.evaluate(
                "v => v.isConnected && v.paused && v.currentTime === 0"
            )
            check_width()
            page.mouse.move(*point(5.5))
            expect(tooltip).to_contain_text("断流")
            expect(image).to_have_count(0)
            page.mouse.up()
            expect(media.get_by_text("此处断流，已停止回放")).to_be_visible()
            assert not errors, errors
            context.close()
            print(width, "竖屏画幅、设置避让、目标帧、主题、字幕和断流优先通过")
            return
        if check_editions:
            versions = page.get_by_role("group", name="逐字稿版本", exact=True)
            pane = page.get_by_label("逐字稿分片", exact=True)
            first = pane.locator(
                f'article[data-source-segment-ids~="{key(100)}"] [data-source]'
            ).first
            evidence = page.get_by_role("group", name="修改依据", exact=True)
            subtitle = media.get_by_role("note", name="视频字幕")
            rail = media.get_by_role("slider", name="会话回放位置")
            expect(versions).to_have_count(0)
            expect(first).to_have_text("财经观察华兴。")
            expect(evidence).to_have_count(0)
            expect(subtitle).to_have_text("财经观察华兴。")
            # 保持暂停，先停在非零位置，避免重挂播放器后回到零点也通过测试。
            page.wait_for_function("""() => {
                const v = document.querySelector('video[aria-label="录像播放器"]');
                return v?.readyState >= 2 && !v.seeking && v.paused;
            }""")
            node = video.element_handle()
            assert node
            node.evaluate("v => {v.currentTime = 0.4}")
            expect(rail).to_have_value("400")
            page.wait_for_function("v => !v.seeking && v.paused", arg=node)
            before = node.evaluate("v => v.currentTime")

            for detail in ("财静观察华兴。", "财经术语同音误识", "华星", "华新"):
                expect(pane).not_to_contain_text(detail)
            expect(page.get_by_role("switch", name="显示无文字时段")).to_have_count(0)
            expect(page.get_by_role("status", name="阅读模式")).to_have_count(0)
            pane.scroll_into_view_if_needed()
            expect(first).to_be_in_viewport()
            activate(tabs.get_by_role("button", name="时间轴", exact=True))
            activate(tabs.get_by_role("button", name="逐字稿", exact=True))
            expect(first).to_have_text("财经观察华兴。")
            expect(subtitle).to_have_text("财经观察华兴。")
            expect(rail).to_have_value("400")
            assert node.evaluate("v => v.isConnected && v.paused && !v.seeking")
            assert node.evaluate("v => v.currentTime") == before
            check_width()
            assert calls == [0], calls
            assert not errors, errors
            context.close()
            print(width, "仅校对稿、无额外控件及字幕播放隔离通过")
            return
        if check_captions:
            subtitle = media.get_by_role("note", name="视频字幕")
            rail = media.get_by_role("slider", name="会话回放位置")
            toggle = media.get_by_role("button", name="字幕", exact=True)
            dialog = page.get_by_role("dialog", name="字幕设置", exact=True)
            page.wait_for_function("""() => {
                const v = document.querySelector('video[aria-label="录像播放器"]');
                return v?.readyState >= 2 && !v.seeking && v.paused;
            }""")
            before = video.evaluate("v => v.currentTime")
            position = rail.input_value()

            def check_toggle(enabled: bool) -> None:
                expect(dialog).to_have_count(0)
                expect(toggle).to_have_attribute(
                    "aria-pressed", "true" if enabled else "false"
                )
                expect(toggle).to_have_attribute(
                    "title", "关闭字幕" if enabled else "开启字幕"
                )
                if enabled:
                    expect(subtitle).to_have_text("样本校对")
                    check_caption_bounds()
                else:
                    expect(subtitle).to_be_hidden()
                expect(video).to_have_js_property("paused", True)
                expect(video).to_have_js_property("currentTime", before)
                expect(rail).to_have_value(position)
                check_width()

            def check_caption_bounds() -> None:
                expect(subtitle).to_be_visible()
                subtitle.evaluate(
                    """async note => {
                    await Promise.all(note.parentElement.getAnimations().map(a => a.finished));
                    const media = note.closest('[aria-label="媒体回放"]');
                    const frame = media.querySelector('video:not([hidden])').getBoundingClientRect();
                    const bounds = note.getBoundingClientRect();
                    if (bounds.top < frame.top - 1 || bounds.bottom > frame.bottom + 1 ||
                        bounds.left < frame.left - 1 || bounds.right > frame.right + 1 ||
                        note.scrollWidth > note.clientWidth + 1 || note.scrollHeight > note.clientHeight + 1)
                        throw Error("字幕超出播放画面或文字被裁剪");
                    const controls = [...media.querySelectorAll('button, input[type="range"]')].map(
                        button => button.getAttribute('aria-label') === "播放视频"
                            ? button.querySelector("svg") : button
                    ).filter(el => el?.checkVisibility({opacityProperty: true, visibilityProperty: true}));
                    for (const control of controls) {
                        const box = control.getBoundingClientRect();
                        if (bounds.left < box.right && bounds.right > box.left &&
                            bounds.top < box.bottom && bounds.bottom > box.top)
                            throw Error("字幕与播放控件重叠 " +
                                (control.closest('button')?.ariaLabel || control.ariaLabel));
                    }
                }"""
                )

            check_toggle(True)
            activate(toggle)
            check_toggle(False)
            activate(toggle)
            check_toggle(True)
            if not mobile:
                activate(media.get_by_role("button", name="全屏", exact=True))
                page.wait_for_function("() => !!document.fullscreenElement")
                toggle.press("Space")
                check_toggle(False)
                toggle.press("Enter")
                check_toggle(True)
                expect(toggle).to_be_focused()
                activate(media.get_by_role("button", name="退出全屏"))
                page.wait_for_function("() => !document.fullscreenElement")
            assert not errors, errors
            context.close()
            print(width, "暂停时一键开关字幕、校对优先和控件避让通过")
            return
        settings = more
        if empty_documents or check_background:
            activate(more)
            expect(options).to_be_visible()
            expect(options.get_by_role("group", name="回放缺口处理")).to_have_count(0)
            activate(more)
        else:
            panel = options
            expect(panel).to_have_count(0)

            # 仅画面占据面板高度，模式选择和回看提示均不在画面下方占位。
            def check_frame() -> None:
                assert media.evaluate("""node => {
                    const frame = node.querySelector('video:not([hidden])').parentElement;
                    return node.lastElementChild === frame &&
                        Math.abs(node.getBoundingClientRect().bottom -
                            frame.getBoundingClientRect().bottom) <= 2;
                }""")

            check_frame()
            activate(settings)
            expect(panel).to_be_visible()
            check_width()
            continuous = media.get_by_role("button", name="连续观看", exact=True)
            original_time = media.get_by_role("button", name="核对原始时间", exact=True)
            expect(continuous).to_have_attribute("aria-pressed", "true")
            expect(original_time).to_have_attribute("aria-pressed", "false")
            if check_continuous:
                activate(settings)
                expect(panel).to_have_count(0)
                if not mobile:
                    activate(media.get_by_role("button", name="全屏", exact=True))
                    page.wait_for_function("() => !!document.fullscreenElement")
                    settings.press("Enter")
                    expect(panel).to_be_visible()
                    assert panel.evaluate(
                        "node => document.fullscreenElement.contains(node)"
                    )
                    continuous.press("ArrowRight")
                    expect(original_time).to_have_attribute("aria-pressed", "true")
                    original_time.press("ArrowLeft")
                    expect(continuous).to_have_attribute("aria-pressed", "true")
                    activate(settings)
                    activate(media.get_by_role("button", name="退出全屏"))
                    page.wait_for_function("() => !document.fullscreenElement")
                rail = media.get_by_role("slider", name="会话回放位置")
                skipped = media.get_by_text("已略过 3 秒", exact=True)
                review = media.get_by_role("button", name="回看缺口")
                expect(rail).to_have_value("0")
                expect(skipped).to_have_count(0)
                check_width()
                # 仅由用户启动一次。确认每片真正解码，不能把预载或更换 src 当成播放。
                activate(media.get_by_role("button", name="播放", exact=True))
                for segment in (10, 11, 12):
                    page.wait_for_function(
                        """id => {
                            const v = document.querySelector(
                                '[aria-label="媒体回放"] video:not([hidden])'
                            );
                            return v?.src.endsWith(id) && v.readyState >= 2 &&
                                !v.paused && !v.seeking && v.currentTime > 0.05;
                        }""",
                        arg=key(segment),
                    )
                    if segment != 12:
                        expect(skipped).to_have_count(0)
                expect(skipped).to_be_visible()
                expect(review).to_be_visible()
                check_frame()
                assert 7000 <= int(rail.input_value()) < 9000
                check_width()
                assert review.evaluate("""button => {
                    const rect = button.getBoundingClientRect();
                    const rail = button.closest('.player-frame').querySelector('.player-controls');
                    const target = document.elementFromPoint(
                        rect.left + rect.width / 2, rect.top + rect.height / 2);
                    return button.contains(target) && rect.bottom <= rail.getBoundingClientRect().top;
                }"""), "回看缺口的触控区域必须位于进度条上方且能直接点击"
                activate(review)
                expect(rail).to_have_value("4000")
                expect(media.get_by_text("此处断流，已停止回放")).to_be_visible()
                expect(
                    media.get_by_role("button", name="跳过缺口 · 00:00:07")
                ).to_be_visible()
                expect(video).to_have_count(0)
                assert media.evaluate(
                    "node => Array.from(node.querySelectorAll('video')).every(v => v.paused)"
                )
                check_width()
                assert not errors, errors
                context.close()
                print(width, "连续观看跨断流至后片，回看缺口停在原始 4 秒通过")
                return
            # 原跨片停播、手动跳过与阅读位置断言继续在原始时间模式核验。
            activate(original_time)
            expect(original_time).to_have_attribute("aria-pressed", "true")
            expect(continuous).to_have_attribute("aria-pressed", "false")
            activate(settings)
            expect(panel).to_have_count(0)
        if check_background:

            def leave_player() -> None:
                page.evaluate("""() => {
                    history.pushState({}, "", "/contents");
                    window.dispatchEvent(new PopStateEvent("popstate"));
                }""")

            def current_video():
                # 首次加载可能用就绪的录像分片替换初始节点。
                page.wait_for_function(
                    """()=>document.querySelector('video[aria-label=录像播放器]')?.readyState >= 2"""
                )
                current = video.element_handle()
                assert current
                return current

            activate(more)
            button = options.get_by_role("button", name="允许后台播放")
            expect(button).to_have_attribute("aria-pressed", "false")
            activate(button)
            expect(options).to_have_count(0)
            activate(more)
            expect(button).to_have_attribute("aria-pressed", "true")
            activate(more)
            node = current_video()
            node.evaluate("v=>v.play()")
            leave_player()
            bar = page.get_by_role("region", name="后台播放器")
            expect(bar).to_be_visible()
            assert node.evaluate(
                "v=>v.isConnected && !!v.closest('[inert]') && !v.paused"
            )
            page.wait_for_function("v=>v.currentTime>0.2", arg=node)
            activate(bar.get_by_role("button", name="暂停后台播放"))
            page.wait_for_function("v=>v.paused", arg=node)
            mute = bar.get_by_role("button", name="后台静音", exact=True)
            if not mute.count():
                activate(bar.get_by_role("button", name="取消后台静音"))
            activate(mute)
            page.wait_for_function("v=>v.muted", arg=node)
            activate(bar.get_by_role("button", name="继续后台播放"))
            page.wait_for_function("v=>!v.paused", arg=node)
            activate(bar.get_by_role("button", name="返回播放页面"))
            expect(bar).to_have_count(0)
            expect(video).to_be_visible()
            assert node.evaluate("v=>v.isConnected && !v.closest('[inert]')")
            leave_player()
            activate(bar.get_by_role("button", name="结束后台播放"))
            page.wait_for_function("v=>!v.isConnected && v.paused", arg=node)
            expect(bar).to_have_count(0)
            print(width, "允许后台播放、暂停、静音、继续、返回原节点和结束通过")

            page.go_back()
            node = current_video()
            activate(more)
            expect(button).to_have_attribute("aria-pressed", "false")
            activate(more)
            if not mobile and page.evaluate("document.pictureInPictureEnabled"):
                activate(more)
                activate(options.get_by_role("button", name="画中画", exact=True))
                page.wait_for_function(
                    "v=>document.pictureInPictureElement===v", arg=node
                )
                node.evaluate("v=>v.play()")
                leave_player()
                page.wait_for_function(
                    "v=>!!v.closest('[inert]') && !v.paused", arg=node
                )
                expect(bar).to_have_count(0)
                page.evaluate("document.exitPictureInPicture()")
                page.wait_for_function(
                    "v=>v.isConnected && !v.closest('[inert]') && !v.paused", arg=node
                )
                print(width, "画中画退出恢复原标签和播放通过")
            else:
                node.evaluate("v=>v.play()")
            leave_player()
            page.wait_for_function("v=>!v.isConnected && v.paused", arg=node)
            expect(bar).to_have_count(0)
            assert not errors, errors
            context.close()
            print(width, "默认切走暂停通过")
            return
        expect(media.locator("[data-topic-node]")).to_have_count(
            0 if empty_documents else 1
        )
        subtitle = media.get_by_role("note", name="视频字幕")
        if empty_documents:
            expect(subtitle).to_have_count(0)
        else:
            expect(subtitle).to_have_text("离线分片 0")
            subtitle_box = subtitle.bounding_box()
            rail_box = media.get_by_role("slider", name="会话回放位置").bounding_box()
            assert subtitle_box and rail_box
            assert subtitle_box["y"] + subtitle_box["height"] <= rail_box["y"]
        for name in ("时间轴", "逐字稿"):
            tab = tabs.get_by_role("button", name=name, exact=True)
            # 新页签就地替换一个图标，历史运行包的名称和处理状态各有一个图标。
            icon = tab.locator(':scope > svg[aria-hidden="true"]')
            if not icon.count():
                icon = tab.get_by_text(name, exact=True).locator(
                    'svg[aria-hidden="true"]'
                )
            expect(icon).to_be_visible()
        for name in ("阅读设置", "导出逐字稿", "专注阅读"):
            expect(page.get_by_role("button", name=name, exact=True)).to_have_count(0)
        left, player = (node.bounding_box() for node in (tabs, media))
        assert left
        assert player
        reading = page.locator("[data-reading-panel]")
        bounds = reading.bounding_box()
        assert bounds
        collapse = media.get_by_role("button", name="收起画面")
        expand = media.get_by_role("button", name="展开画面")
        if mobile:
            assert player["y"] + player["height"] <= left["y"]
            original_video = video.element_handle()
            assert original_video
            slider = media.get_by_role("slider", name="会话回放位置")
            original_position = slider.input_value()
            activate(collapse)
            expect(expand).to_have_attribute("aria-expanded", "false")
            expect(media.get_by_role("slider", name="音量")).to_be_visible()
            expect(media.get_by_role("button", name="播放", exact=True)).to_be_enabled()
            expect(slider).to_have_value(original_position)
            assert original_video.evaluate("n=>n.isConnected && n.paused")
            smaller = media.bounding_box()
            assert smaller and smaller["height"] < player["height"] - 32
            if width == 320:
                cc = media.get_by_role("button", name="字幕", exact=True)
                play = media.get_by_role("button", name="播放", exact=True)
                cc_box, play_box = cc.bounding_box(), play.bounding_box()
                assert cc_box and play_box
                assert abs(cc_box["y"] - play_box["y"]) < 1
                assert (
                    cc_box["height"] >= 44
                    and cc_box["x"] >= play_box["x"] + play_box["width"]
                )
            assert smaller["y"] + smaller["height"] <= tabs.bounding_box()["y"]
            check_width()
            activate(expand)
            expect(collapse).to_have_attribute("aria-expanded", "true")
            expect(slider).to_have_value(original_position)
            assert original_video.evaluate("n=>n.isConnected && n.paused")
            if not empty_documents:
                expect(subtitle).to_have_text("离线分片 0")
        else:
            expect(collapse).to_have_count(0)
            assert left["x"] + left["width"] < player["x"]
            total = reading.evaluate("n=>n.parentElement.clientWidth")
            assert abs(bounds["width"] - min(0.58 * total, total - 364)) < 2, (
                bounds,
                total,
            )
            assert player["width"] >= 351
            bottom = page.locator("#app-workspace").evaluate("""node => {
                const padding = parseFloat(getComputedStyle(node.firstElementChild).paddingBottom);
                return node.getBoundingClientRect().bottom - padding;
            }""")
            assert abs(bounds["y"] - player["y"]) < 2, bounds
            assert abs(bounds["y"] + bounds["height"] - bottom) < 2, (bounds, bottom)
        if empty_documents:
            expect(media.locator("dl, h2")).to_have_count(0)
            assert media.evaluate(
                "node => node.clientHeight === node.firstElementChild.offsetHeight"
            ), "播放器下方不应保留统计区"
            expect(
                page.get_by_role("heading", name="暂无逐字稿", exact=True)
            ).to_be_visible()
            expect(
                reading.locator('[data-reading-placeholder="逐字稿"] svg')
            ).to_be_visible()
            tabs.get_by_role("button", name="逐字稿").press("ArrowRight")
            expect(tabs.get_by_role("button", name="时间轴")).to_be_focused()
            expect(
                page.get_by_role("heading", name="时间轴尚未生成", exact=True)
            ).to_be_visible()
            expect(
                reading.locator('[data-reading-placeholder="时间轴"] svg')
            ).to_be_visible()
            if not mobile:
                assert reading.bounding_box() == bounds
                timeline_body = page.get_by_role("region", name="主题时间轴").locator(
                    'div[tabindex="0"]'
                )
                assert (
                    timeline_body.evaluate(
                        "n => getComputedStyle(n).overscrollBehaviorY"
                    )
                    == "contain"
                )
            original = video.element_handle()
            expect(media.get_by_role("button", name="1 处录像缺口")).to_have_count(0)
            expect(media.get_by_role("button", name="前进 10 秒")).to_have_count(0)
            expect(media.get_by_role("button", name="后退 10 秒")).to_have_count(0)
            play = media.get_by_role("button", name="播放", exact=True)
            time = media.get_by_text("/ 00:00:09", exact=True)
            volume = media.get_by_role("button", name="静音", exact=True)
            speed = media.get_by_role("combobox", name="播放速度")
            fullscreen = media.get_by_role("button", name="全屏", exact=True)
            # 实际切换回看倍速，核对浏览器解码速率和原视频节点，避免只改选择框。
            expect(speed.get_by_role("option")).to_have_count(5)
            for value in ("0.5", "1.5", "2", "3", "1"):
                speed.select_option(value)
                expect(speed).to_have_value(value)
                page.wait_for_function(
                    """rate => document.querySelector('[aria-label="媒体回放"] video:not([hidden])')?.playbackRate === rate""",
                    arg=float(value),
                    timeout=3500,
                )
            controls = [play, volume, speed]
            picture = media.get_by_role("button", name="画中画", exact=True)
            expect(picture).to_have_count(0)
            if page.evaluate("document.pictureInPictureEnabled"):
                activate(more)
                expect(picture).to_be_visible()
                activate(more)
            controls.append(fullscreen)
            boxes = [control.bounding_box() for control in controls]
            assert all(boxes)
            assert all(a["x"] < b["x"] for a, b in pairwise(boxes))
            time_box = time.bounding_box()
            assert time_box
            if player["width"] <= 512:
                assert time_box["y"] < boxes[0]["y"], "窄屏时间应位于按钮上一行"
            else:
                assert boxes[0]["x"] < time_box["x"] < boxes[1]["x"], (
                    "时间应位于播放与音量之间"
                )
            marker = media.get_by_role("button", name="断流 · 00:00:04", exact=False)
            marker.focus()
            expect(media.get_by_role("tooltip")).to_contain_text("断流")
            assert original
            assert original.evaluate("node => node.isConnected")
            check_width()
            marker.press("Enter")
            expect(page.get_by_text("此处断流，已停止回放")).to_be_in_viewport()
            expect(media.get_by_role("note", name="视频字幕")).to_have_count(0)
            rail = media.get_by_role("slider", name="会话回放位置")
            expect(rail).to_have_value("4000")
            expect(marker).to_be_focused()
            expect(video).to_have_count(0)
            skip = media.get_by_role("button", name="跳过缺口 · 00:00:07")
            expect(skip).to_have_text("跳过缺口")
            expect(media.get_by_role("tooltip")).to_have_count(0)
            skip_box = skip.bounding_box()
            box = rail.bounding_box()
            assert box
            assert skip_box
            assert (
                abs(skip_box["x"] + skip_box["width"] / 2 - box["x"] - box["width"] / 2)
                < 2
            )
            assert skip_box["y"] + skip_box["height"] <= box["y"]
            actions = media.locator(".player-actions").bounding_box()
            message = media.get_by_text(
                "此处断流，已停止回放", exact=True
            ).bounding_box()
            assert (
                actions and message and actions["y"] + actions["height"] <= message["y"]
            )
            if mobile:
                assert skip_box["height"] >= 44
            check_width()
            gap_point = {"x": 7 + (box["width"] - 14) * 5.5 / 9, "y": box["height"] / 2}
            if mobile:
                rail.tap(position=gap_point)
            else:
                rail.click(position=gap_point)
            assert 4000 <= int(rail.input_value()) < 7000
            expect(page.get_by_text("此处断流，已停止回放")).to_be_in_viewport()
            # 暂扣目标分片响应，验收拖动时直接进入缓冲、保持播放意图，直至目标录像开始播放。
            hold_media = True
            seek_point = {
                "x": 7 + (box["width"] - 14) * 7.5 / 9,
                "y": box["height"] / 2,
            }
            with page.expect_request("**/playback/" + key(12)):
                if mobile:
                    rail.tap(position=seek_point)
                else:
                    rail.click(position=seek_point)
            expect(media.get_by_text("正在缓冲", exact=True)).to_be_visible()
            expect(
                media.get_by_role("button", name="暂停视频", exact=True)
            ).to_be_visible()
            expect(
                media.get_by_role("button", name="播放视频", exact=True)
            ).to_have_count(0)
            assert held_media, "目标录像应保持等待响应"
            failed = video.element_handle()
            assert failed
            hold_media = False
            with page.expect_request("**/playback/" + key(12)):
                for route, _, _, _ in held_media:
                    route.fulfill(status=429, json={"detail": "回放繁忙，请稍后重试"})
            page.wait_for_function("""() => {
                const video = document.querySelector('video:not([hidden])');
                return video && !video.paused && video.readyState >= 3;
            }""")
            assert not failed.evaluate("node => node.isConnected"), (
                "临时失败后应重新加载录像"
            )
            expect(media.get_by_text("视频加载失败", exact=False)).to_have_count(0)
            expect(media.get_by_text("正在缓冲", exact=True)).to_have_count(0)
            check_width()
            assert not errors, errors
            context.close()
            print(width, "空文稿、进度条缺口、延迟分片及 429 自动恢复通过")
            return
        expect(media.get_by_label("播放速度")).to_be_visible()
        if mobile:
            # 收起、展开会改变媒体高度。等待实际测量值写回，再检查吸顶几何。
            page.wait_for_function(
                """() => {
                const el = document.querySelector('.live-player');
                const offset = el?.parentElement.style.getPropertyValue('--player-height');
                return el && Math.abs(parseFloat(offset) - el.getBoundingClientRect().height) < 1;
            }""",
                timeout=3500,
            )
        # 补长工作区，验证外层滚动时页签紧贴工作区或播放器下沿。
        delta = tabs.evaluate(
            """(tabs, mobile) => {
          const panel = tabs.closest('[data-reading-panel]');
          const ws = document.querySelector('#app-workspace');
          const spacer = document.createElement('div');
          spacer.style.height = '120vh';
          panel.parentElement.after(spacer);
          const start = ws.scrollTop;
          const top = ws.getBoundingClientRect().top;
          const media = document.querySelector('[aria-label="媒体回放"]');
          const header = ws.querySelector('.detail-header');
          const height = header.getBoundingClientRect().height;
          const pin = innerHeight >= 620 && height <= ws.clientHeight / 4;
          if (header.hasAttribute('data-pinned') !== pin) throw Error("标题吸顶条件不符");
          const offset = (pin ? height : 0) + (mobile ? media.getBoundingClientRect().height : 0);
          ws.scrollTop += panel.getBoundingClientRect().top - top - offset + 36;
          const box = header.getBoundingClientRect();
          const delta = [pin ? box.top - top : Math.max(0, box.bottom - top),
            tabs.getBoundingClientRect().top - top - offset];
          if (mobile) delta.push(media.getBoundingClientRect().bottom - top - offset);
          spacer.remove();
          ws.scrollTop = start;
          return delta;
        }""",
            mobile,
        )
        assert max(map(abs, delta)) < 2, delta
        if mobile:
            workspace = page.locator("#app-workspace")
            workspace.evaluate("n=>n.scrollTop=n.scrollHeight")
            assert media.evaluate(
                """n=>Math.abs(n.getBoundingClientRect().top -
                    (document.querySelector('.detail-header[data-pinned]')?.getBoundingClientRect().bottom ??
                     document.querySelector('#app-workspace').getBoundingClientRect().top))<2"""
            )
            assert tabs.evaluate(
                """n=>n.getBoundingClientRect().top>=document.querySelector('[aria-label="媒体回放"]').getBoundingClientRect().bottom"""
            )
        else:
            rail = media.get_by_label("会话回放位置")
            box = rail.bounding_box()
            assert box
            # 对准第 8.5 秒，避免像素取整恰好落到秒边界；提示显示指针时间。
            rail.hover(position={"x": 7 + (box["width"] - 14) * 8.5 / 9, "y": 10})
            tooltip = media.get_by_role("tooltip")
            expect(tooltip).to_contain_text("00:00:08")
            expect(tooltip).to_contain_text("跨页主题")
        activate(page.get_by_role("button", name="复制场次编号"))
        expect(page.get_by_label("待复制内容")).to_have_value(key(1))
        activate(page.get_by_role("button", name="关闭", exact=True))
        expect(page.locator("[data-source]").first).to_have_css("font-size", "18px")
        if not mobile:
            page.locator("[data-source]").first.evaluate("""node => {
                const range = document.createRange();
                range.selectNodeContents(node);
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
            }""")
            expect(
                page.get_by_role("button", name="复制选文", exact=True)
            ).to_be_visible()
            expect(
                page.get_by_role("button", name="复制引用", exact=True)
            ).to_have_count(0)
            page.evaluate("window.getSelection().removeAllRanges()")
        activate(tabs.get_by_role("button", name="时间轴", exact=True))
        expect(page.get_by_role("button", name="导出时间轴", exact=True)).to_have_count(
            0
        )
        timeline = page.get_by_role("region", name="主题时间轴")
        expect(timeline.get_by_role("searchbox", name="搜索整场时间轴")).to_be_visible()
        expect(timeline.get_by_title("查看逐字稿引用")).to_have_count(0)
        expect(timeline.get_by_role("button", name="复制主题和摘要")).to_have_count(1)
        activate(tabs.get_by_role("button", name="逐字稿", exact=True))
        expect(video).to_be_visible()
        transcript = page.get_by_label("逐字稿分片")
        if not mobile:
            reading = page.locator("[data-reading-panel]")
            workspace = page.locator("#app-workspace")
            before_panel, before_tabs = reading.bounding_box(), tabs.bounding_box()
            before_page = workspace.evaluate("n => n.scrollTop")
        tabs_before_scroll = tabs.bounding_box()
        # 连续短段落共用段头。按内容实际高度选取离底部 80 像素的回看位置。
        expect(transcript).to_be_visible()
        transcript.dispatch_event("wheel", {"deltaY": 120})
        page.wait_for_timeout(100)
        transcript.evaluate(
            "node => node.scrollTop = node.scrollHeight - node.clientHeight - 80"
        )
        geometry = transcript.evaluate(
            "n => [n.scrollTop, n.scrollHeight, n.clientHeight, "
            "n.querySelectorAll('article').length]"
        )
        assert tabs.bounding_box() == tabs_before_scroll
        assert geometry[0] > 0, geometry
        assert geometry[1] - geometry[0] - geometry[2] > 24, geometry
        if not mobile:
            assert reading.bounding_box() == before_panel
            assert tabs.bounding_box() == before_tabs
            assert workspace.evaluate("n => n.scrollTop") == before_page
            assert (
                transcript.evaluate("n => getComputedStyle(n).overscrollBehaviorY")
                == "contain"
            )
        # 暂停时自由阅读不回跳，主动跟随后只移动逐字稿。
        timeline_slider = media.get_by_role("slider", name="会话回放位置")
        current_position = timeline_slider.input_value()
        return_to_playback = page.get_by_role("button", name="回到当前播放位置")
        visible_playback = """() => {
            const panel = document.querySelector('[aria-label="逐字稿分片"]');
            const row = panel?.querySelector('[data-playing-transcript="true"]');
            if (!row) return false;
            const a = panel.getBoundingClientRect(), b = row.getBoundingClientRect();
            return b.top >= a.top - 1 && b.bottom <= a.bottom + 1;
        }"""
        away = "node => node.scrollTop = node.scrollHeight - node.clientHeight - 80"
        if not page.evaluate(visible_playback):
            expect(return_to_playback).to_be_visible()
            activate(return_to_playback)
            page.wait_for_function(visible_playback)
            assert timeline_slider.input_value() == current_position
            transcript.evaluate(away)
            expect(return_to_playback).to_be_visible()
            free_position = transcript.evaluate("node=>node.scrollTop")
            expect(page.get_by_role("status", name="阅读模式")).to_have_count(0)
            # 跨过旧版的五秒计时，确认没有迟到的滚动。
            page.wait_for_timeout(5300)
            assert transcript.evaluate("node=>node.scrollTop") == free_position
            expect(return_to_playback).to_be_visible()
            activate(return_to_playback)
            page.wait_for_function(visible_playback)
            expect(return_to_playback).to_have_count(0)
            assert timeline_slider.input_value() == current_position
            print(width, "手动阅读保持原位、主动恢复跟随通过")
            transcript.evaluate(away)
        search = page.get_by_role("searchbox", name="搜索整场逐字稿")
        expect(search).to_be_visible()
        expect(page.get_by_text("正在回看", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="跳到当前页末尾")).to_have_count(0)
        expect(page.get_by_text("25 段", exact=True)).to_have_count(0)
        expect(page.get_by_text("1 处缺口", exact=True)).to_have_count(0)
        tab_box, search_box = tabs.bounding_box(), search.bounding_box()
        assert tab_box
        assert search_box
        assert 0 <= search_box["y"] - tab_box["y"] - tab_box["height"] <= 16
        position = transcript.evaluate("node => node.scrollTop")
        original = video.element_handle()
        for name in ("时间轴", "逐字稿"):
            activate(tabs.get_by_role("button", name=name, exact=True))
            assert original
            assert original.evaluate("node => node.isConnected")
        assert position > 0
        assert transcript.evaluate("node => node.scrollTop") == position
        # 手动阅读持续生效，播放跨片也只更新高亮。
        transcript.dispatch_event("wheel", {"deltaY": -40})
        transcript.evaluate("node => node.scrollTop -= 40")
        position = transcript.evaluate("node => node.scrollTop")
        video.evaluate("v => v.play()")
        page.wait_for_function(
            "id => document.querySelector('video')?.src.endsWith(id)", arg=key(11)
        )
        after = transcript.evaluate("node => node.scrollTop")
        assert after == position, (
            "手动阅读期间跨片播放抢走了阅读位置",
            position,
            after,
        )
        expect(page.get_by_text("此处断流，已停止回放")).to_be_visible()
        expect(video).to_have_count(0)
        # 连续正文接排后，桌面视口内可能已经完整显示跳过缺口后的分片。
        next_visible = transcript.get_by_role(
            "button", name="离线分片 7", exact=True
        ).evaluate(
            """node => {
                const panel = node.closest('[aria-label="逐字稿分片"]').getBoundingClientRect()
                const rect = node.getBoundingClientRect()
                return rect.top >= panel.top && rect.bottom <= panel.bottom
            }"""
        )
        activate(page.get_by_role("button", name="跳过缺口 · 00:00:07"))
        page.wait_for_function(
            "id => {const v=document.querySelector('video');"
            "return v?.src.endsWith(id)&&v.currentTime>0}",
            arg=key(12),
        )
        if return_to_playback.is_visible():
            activate(return_to_playback)
        page.wait_for_function(visible_playback, timeout=7000)
        if not next_visible:
            assert transcript.evaluate("node => node.scrollTop") < position
        activate(transcript.get_by_role("button", name="离线分片 3", exact=True))
        page.wait_for_function(
            "id => {const v=document.querySelector('video');"
            "return v?.src.endsWith(id)&&Math.abs(v.currentTime-1)<0.25&&!v.seeking}",
            arg=key(11),
        )
        expect(transcript.locator('[data-playing-transcript="true"]')).to_contain_text(
            "离线分片 3"
        )
        page.wait_for_function(
            "() => !document.querySelector('video:not([hidden])')?.paused"
        )
        activate(media.get_by_role("button", name="暂停", exact=True))
        expect(
            transcript.locator("[data-transcript-paragraph][data-selected]")
        ).to_have_count(1)
        if mobile:
            activate(collapse)
            expect(expand).to_be_visible()
        activate(tabs.get_by_role("button", name="时间轴", exact=True))
        activate(page.get_by_role("button", name="定位主题录像 00:00:07", exact=True))
        if mobile:
            expect(collapse).to_have_attribute("aria-expanded", "true")
            expect(expand).to_have_count(0)
        expect(video).to_have_attribute("src", playback + "/" + key(12))
        topic = page.get_by_role("button", name="跨页主题", exact=False)
        expect(topic).to_have_attribute("aria-current", "time")
        expect(transcript).to_be_hidden()
        activate(topic)
        expect(transcript).to_be_hidden()
        prior_position = timeline_slider.input_value()
        expect(video).to_have_js_property("paused", True)
        expect(timeline.get_by_role("button", name="查看关联逐字稿")).to_have_count(0)
        expect(topic).to_have_attribute("aria-current", "time")
        check_width()
        expect(transcript).to_be_hidden()
        expect(video).to_have_js_property("paused", True)
        assert timeline_slider.input_value() == prior_position
        activate(tabs.get_by_role("button", name="逐字稿", exact=True))
        before_search = timeline_slider.input_value()
        search.fill("离线分片 51")
        expect(transcript.locator("mark")).to_have_text("离线分片 51")
        assert calls == [0, 25, 50], calls
        expect(transcript.get_by_role("article")).to_have_count(75)
        expect(transcript.locator("mark[data-active-search-hit]")).to_have_text(
            "离线分片 51"
        )
        assert timeline_slider.input_value() == before_search
        expect(transcript.locator('article[aria-current="true"]')).to_have_count(0)
        active_paragraph = transcript.locator("[data-transcript-paragraph]").filter(
            has=page.locator("mark[data-active-search-hit]")
        )
        if not mobile:
            transcript.locator("mark[data-active-search-hit]").hover()
        activate(active_paragraph.get_by_role("button", name="复制本段逐字稿"))
        area = page.get_by_role("textbox", name="待复制内容")
        expect(area).to_have_value("离线分片 51")
        expect(area).to_be_focused()
        assert area.evaluate(
            "n => n.selectionStart === 0 && n.selectionEnd === n.value.length"
        )
        activate(page.get_by_role("dialog").get_by_role("button", name="关闭"))
        expect(page.get_by_role("dialog")).to_have_count(0)
        check_width()
        search.press("Escape")
        expect(search).to_be_focused()
        expect(transcript.get_by_role("article")).to_have_count(75)
        assert page.get_by_text("离线分片 51", exact=True).evaluate(
            """node => {
                const panel = node.closest('[aria-label="逐字稿分片"]').getBoundingClientRect()
                const rect = node.getBoundingClientRect()
                return rect.top >= panel.top && rect.bottom <= panel.bottom
            }"""
        ), "清空后应显示命中段落的上下文"
        search.fill("离线分片")
        expect(transcript.locator("mark")).to_have_count(75)
        assert transcript.locator("mark").first.evaluate(
            "node => node.getClientRects().length === 1"
        )
        search.fill("未命中")
        expect(page.get_by_text("没有找到匹配的内容")).to_be_visible()
        activate(page.get_by_role("button", name="清空逐字稿搜索", exact=True))
        expect(search).to_be_focused()
        expect(search).to_have_value("")
        connection = page.get_by_role("contentinfo").get_by_role(
            "button", name="更新暂缓"
        )
        expect(connection).to_be_visible(timeout=10000)
        expect(page.get_by_role("dialog", name="实时更新说明")).to_have_count(0)
        activate(connection)
        detail = page.get_by_role("dialog", name="实时更新说明")
        expect(detail).to_be_visible()
        expect(detail).to_contain_text("直播和录制状态可能有延迟")
        activate(detail.get_by_role("button", name="关闭"))
        expect(detail).to_have_count(0)
        check_width()
        assert not errors, errors
        context.close()
        print(width, "跨片、断流、时间跳转、高亮、引用、整场搜索、复制与空状态通过")
        return
    switch = page.get_by_role("group", name="切换工作区")
    expect(switch).to_be_visible()
    expect(page.get_by_role("region", name="AI 问答")).to_have_count(0)
    if mobile:
        footer = page.get_by_role("contentinfo")
        trigger = footer.get_by_test_id("platform-auth-trigger")
        for visible_height in (height - 96, height):
            page.set_viewport_size({"width": width, "height": visible_height})
            expect(footer).to_be_in_viewport(ratio=1)
            expect(trigger).to_be_in_viewport(ratio=1)
            assert footer.evaluate("""node => {
                const rect = node.getBoundingClientRect();
                return rect.height === 40 && rect.bottom <= visualViewport.height
                    && node.scrollWidth <= node.clientWidth;
            }""")
            trigger.tap(trial=True)
        check_width()
    activate(switch.get_by_role("button", name="时间轴", exact=True))
    expect(page.get_by_label("逐字稿分片")).to_be_hidden()
    expect(page.get_by_text("跨页主题", exact=True)).to_be_visible()
    check_width()
    expect(page.get_by_role("button", name="跨页主题")).to_be_disabled()
    pane = page.get_by_label("逐字稿分片", exact=True)
    expect(pane).to_be_hidden()
    assert calls == [0], calls
    activate(switch.get_by_role("button", name="逐字稿", exact=True))
    expect(pane).to_be_visible()
    check_width()
    pane.evaluate("node => node.scrollTop = 72")
    target = page.get_by_text("离线分片 51", exact=True)
    selected = pane.locator('article[aria-current="true"]')
    more = page.get_by_role("button", name="加载更多逐字稿")
    activate(more)
    expect(page.get_by_text("离线分片 25")).to_be_attached()
    if stop:
        with page.expect_request("**/transcript?*cursor=50*"):
            activate(more)
        before = pane.evaluate("node => node.scrollTop")
        assert before > 0
        panel_y = pane.evaluate("node => node.getBoundingClientRect().top")
        respond(pending.pop(), 50)
        expect(target).to_be_attached()
        expect(selected).to_have_count(0)
        assert before == pane.evaluate("node => node.scrollTop")
        assert panel_y == pane.evaluate("node => node.getBoundingClientRect().top")
    else:
        activate(more)
        activate(target)
        expect(selected).to_contain_text("离线分片 51")
        expect(target).to_be_in_viewport(ratio=1)
        assert target.evaluate("""node => Array.from(node.getClientRects())
            .filter(b => b.width > 0 && b.height > 0)
            .every(b => node.contains(
                document.elementFromPoint(b.left+b.width/2, b.top+b.height/2)))
        """), "命中句子被遮挡"
        assert pane.evaluate("node => node.scrollTop") > 72
    check_width()
    assert calls == [0, 25, 50], calls
    if not stop:
        # 模拟没有原生滚动锚定的浏览器，验证真实 EventSource 重建三页快照。
        # 点中后手动滚动但仍看得到该句，重建时也应保留这句的位置。
        pane.evaluate("node => node.dispatchEvent(new Event('scroll'))")
        pane.evaluate("node => node.style.overflowAnchor = 'none'")
        offset = """node => node.getBoundingClientRect().top -
            node.closest('[aria-label="逐字稿分片"]').getBoundingClientRect().top"""
        before = target.evaluate(offset)
        scroll_before = pane.evaluate("node => node.scrollTop")
        rebuilt = True
        api["/api/v1/snapshot"] = {**fixtures["snapshotFixture"], "cursor": "14"}
        assert len(streams) == 1
        with page.expect_request("**/stream?*after=14"):
            streams.pop().fulfill(
                content_type="text/event-stream",
                body='event: stream.reset\ndata: {"reason":"event_gap"}\n\n',
            )
        expect(pane.get_by_text("快照补回的校对稿").first).to_be_attached()
        expect(selected).to_contain_text("离线分片 51")
        after = target.evaluate(offset)
        scroll_after = pane.evaluate("node => node.scrollTop")
        assert abs(after - before) <= 1, (before, after, scroll_before, scroll_after)
        assert calls == [0, 25, 50] * 2, calls
        # 首次暂停时只有 25 段，跨页后补载 50 段。从补载部分移除当前行。
        updates = page.get_by_role("status", name="逐字稿更新")
        expect(updates).to_have_text("有 50 段新内容")
        assert updates.evaluate("node => node.offsetHeight <= 1")
        removed = selected.evaluate("row => row.dataset.sourceSegmentIds.split(' ')[0]")
        assert removed
        api["/api/v1/snapshot"] = {**fixtures["snapshotFixture"], "cursor": "18"}
        with page.expect_request("**/stream?*after=18"):
            streams.pop().fulfill(
                content_type="text/event-stream",
                body='event: stream.reset\ndata: {"reason":"event_gap"}\n\n',
            )
        warning = page.get_by_text("原回看分片不在当前逐字稿中", exact=False)
        expect(warning).to_be_visible()
        expect(updates).to_have_text("有 49 段新内容")
        assert calls == [0, 25, 50] * 3, calls
        check_width()
        activate(page.get_by_role("button", name="关闭分片提示"))
        expect(warning).to_have_count(0)
    assert not errors, errors
    context.close()
    print(
        f"{width}×{height}",
        "通过：手动加载后迟到响应不抢位置"
        if stop
        else "通过：跨页阅读、快照恢复、分片缺失提示与返回",
    )


if __name__ == "__main__":
    require_local_browser()
    with TemporaryDirectory() as folder, sync_playwright() as playwright:
        root = Path(folder).resolve()
        bundle = os.getenv("FININTEL_UI_BUNDLE")
        if bundle:
            root = Path(bundle).resolve(strict=True)
        else:
            subprocess.run(
                [
                    "node_modules/.bin/vite",
                    "build",
                    "--outDir",
                    str(root),
                    "--logLevel",
                    "error",
                ],
                cwd=WEB,
                check=True,
            )
        browser = playwright.chromium.launch(
            channel="chrome", chromium_sandbox=True, headless=True
        )
        try:
            clip = Path(folder) / "sample.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=160x90:rate=10:duration=2",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=duration=2",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    "-movflags",
                    "+faststart",
                    str(clip),
                ],
                check=True,
                timeout=15,
            )
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(clip),
                    "-map",
                    "0:a",
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(clip.with_name("audio.mp4")),
                ],
                timeout=10,
                check=True,
            )
            if "--hover-only" not in sys.argv and "--hls-only" not in sys.argv:
                for width, height in [(320, 640), (1440, 900)]:
                    verify(browser, root, True, width, height, clip, check_modes=True)
            portrait = Path(folder) / "portrait.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(clip),
                    "-vf",
                    "transpose=1",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(portrait),
                ],
                check=True,
                timeout=15,
            )
            if "--hls-only" not in sys.argv:
                for w, h in [(320, 640), (390, 844), (1440, 900)]:
                    verify(browser, root, True, w, h, portrait, check_preview=True)
            if "--hover-only" in sys.argv:
                sys.exit(0)
            playlist = Path(folder) / "index.m3u8"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=160x90:rate=10:duration=30",
                    "-c:v",
                    "libx264",
                    "-threads",
                    "1",
                    "-g",
                    "60",
                    "-sc_threshold",
                    "0",
                    "-f",
                    "hls",
                    "-hls_time",
                    "6",
                    "-hls_playlist_type",
                    "event",
                    "-hls_flags",
                    "omit_endlist",
                    str(playlist),
                ],
                check=True,
                timeout=15,
            )
            audio_dir = playlist.parent / "audio"
            audio_dir.mkdir()
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=duration=30",
                    "-c:a",
                    "aac",
                    "-f",
                    "hls",
                    "-hls_time",
                    "6",
                    "-hls_playlist_type",
                    "event",
                    "-hls_flags",
                    "omit_endlist",
                    str(audio_dir / "index.m3u8"),
                ],
                check=True,
                timeout=15,
            )
            listing = audio_dir / "index.m3u8"
            listing.write_text(
                listing.read_text().replace(".ts\n", ".ts?audio_only=true\n")
            )
            verify(browser, root, True, 1440, 900, playlist, live_sample=True)
            verify(
                browser,
                root,
                True,
                1440,
                900,
                playlist,
                live_sample=True,
                history_sample=True,
            )
            if "--hls-only" in sys.argv:
                sys.exit(0)
            if "--player-only" in sys.argv:
                for w, h in [(320, 640), (1440, 900)]:
                    verify(browser, root, True, w, h, clip, check_continuous=True)
                    verify(browser, root, True, w, h, clip, check_captions=True)
                sys.exit(0)
            for w, h in [(320, 640), (390, 844), (768, 900), (1120, 800), (1440, 900)]:
                verify(browser, root, True, w, h, clip, empty_documents=True)
            verify(browser, root, True, 568, 844, clip, check_captions=True)
            for w, h in [(390, 844), (320, 640), (1440, 900)]:
                verify(browser, root, False, w, h, check_reference=True)
                verify(browser, root, False, w, h, check_resume=True)
                verify(browser, root, True, w, h, clip, check_continuous=True)
                verify(browser, root, True, w, h, clip, check_captions=True)
                verify(browser, root, True, w, h, clip, check_editions=True)
                for stopped in (False, True):
                    verify(browser, root, stopped, w, h)
            for w, h in [(390, 844), (1440, 900)]:
                verify(browser, root, True, w, h, clip, check_background=True)
                verify(browser, root, True, w, h, clip)
        finally:
            browser.close()
