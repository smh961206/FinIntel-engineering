"""仅用本地构建和合成接口执行浏览器检查。永远不调用真实登录入口或网络。"""

import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from playwright.sync_api import Browser, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "apps/web"
sys.path[:0] = [str(ROOT / "scripts"), str(WEB / "scripts")]
from config_status import CONFIG_STATUS_API  # type: ignore[import-not-found]  # noqa: E402
from test_finintel_login_browser import API, SIZES, Guard, inspect_pages, mark  # noqa: E402
from test_live_lookup import line  # type: ignore[import-not-found]  # noqa: E402
from test_tasks_browser import fixtures  # type: ignore[import-not-found]  # noqa: E402

BUNDLE = (WEB / "dist").resolve()


def key(prefix: str) -> str:
    return str(UUID(prefix + "-0000-4000-8000-000000000001"))


LIVE, SOURCE, OLD = (key(x) for x in ("abcd1234", "697109fc", "60f2c9e0"))
CHAPTER, PUBLISHED = (key(x) for x in ("c72f8197", "3715a0df"))


def listing(rows: list[Any]) -> dict[str, Any]:
    return {"items": rows, "next_cursor": None, "total_count": len(rows)}


def samples(guard: Guard) -> dict[str, Any]:
    api = {
        API + "session": fixtures["sessionFixture"],
        API + "health": fixtures["healthFixture"],
        API + "snapshot": fixtures["snapshotFixture"],
        API + "fake/credentials": fixtures["credentialPageFixture"],
        API + "creators": {**listing([]), "accounts": []},
        API + "live-monitors": {"items": []},
        API + "auth-sessions/verification": None,
        **CONFIG_STATUS_API,
    }
    sessions = []
    for index, sid in enumerate((LIVE, SOURCE, OLD)):
        content = key(f"1100000{index}")
        day = (guard.day - timedelta(days=index)).isoformat()
        session: dict[str, Any] = {
            "id": sid,
            "content_id": content,
            "creator_id": key("01020304"),
            "creator_name": "申明辉" if sid == LIVE else "离线合成博主",
            "platform": "douyin" if sid == SOURCE else "bilibili",
            "platform_state": "OFFLINE",
            "session_state": "CLOSED",
            "recording_state": "STOPPED",
            "recording_stop_reason": "STREAM_ENDED",
            "ai_state": "SUCCESS",
            "detected_at": day + "T08:00:00+08:00",
            "started_at": day + "T08:00:00+08:00",
            "ended_at": day + "T08:00:05+08:00",
            "recorded_ms": 5000,
            "revision": 1,
            "stage_health": [],
            "task_groups": [],
            "analysis_progress": {
                "summary_state": "READY",
                "summary_message": "整场总结已生成。",
                "task_id": PUBLISHED if sid == SOURCE else key("99990000"),
                "audio_bps": 10000,
                "transcript_bps": 8000,
                "correction_bps": 8000,
                "reading_bps": 8000,
                "timeline_bps": 8000,
                "empty_asr_ms": 1000,
                "empty_asr_ranges": [{"start_ms": 1000, "end_ms": 2000, "reason": "ASR_EMPTY"}],
            },
        }
        sessions.append(session)
        detail = API + "live-sessions/" + sid
        api[detail] = session
        api[detail + "/playback"] = {"session_id": sid, "items": [], "media_gaps": []}
        path = API + "contents/" + content
        api[path + "/transcript"] = listing([line(0), line(2), line(3), line(4)])
        api[path + "/timeline"] = {
            "content_id": content,
            "version_id": key("99000000"),
            "entries": [],
            "missing_ranges": [{"start_ms": 1000, "end_ms": 2000, "reason": "ASR_MISSING"}],
        }
        api[path + "/live-summary"] = {
            "task_id": PUBLISHED if sid == SOURCE else key("99990000"),
            "session_id": sid,
            "content_id": content,
            "version": "1" * 64,
            "partial": sid == OLD,
            "simulated": False,
            "title": "下播分章汇编",
            "brief": {"heading": "核心摘要", "text": "合成摘要正文。", "anchor_ids": []},
            "sections": [
                {"heading": "资金观察｜流入方向", "text": "先观察流入。", "anchor_ids": []},
                {"heading": "资金观察｜盘后走势", "text": "再观察走势。", "anchor_ids": []},
            ],
            "citations": [],
            "gaps": [],
            "transcribed_bps": 8000,
            "limitations": ["本地摘录"],
        }
    api[API + "live-sessions"] = listing(sessions)
    tasks = []
    for tid in (CHAPTER, PUBLISHED):
        chapter = tid == CHAPTER
        version = key("98276543")
        title = "分章整理 · 已处理 7/7 页 · 本地摘录" if chapter else "核验后发布"
        item = {
            **fixtures["taskFixture"],
            "id": tid,
            "kind": "live.summary",
            "stage": "live.summary",
            "content_id": sessions[1]["content_id"],
            "state": "SUCCESS",
            "progress": 1,
            "result_version_ids": [] if chapter else [version],
            "cancel_allowed": False,
            "delete_blocker": None,
            "context": {
                "live_session_id": SOURCE,
                "platform": "douyin",
                "scope": title,
                "content_title": "合成直播",
                "creator_name": "离线合成博主",
                "result_summary": title,
                "bills": [],
                "simulated": False,
                "result_detail": {
                    "version_id": None if chapter else version,
                    "title": title,
                    "text": "合成正文。",
                    "brief": "合成正文。",
                    "sections": [],
                },
            },
        }
        tasks.append(item)
        path = API + "tasks/" + tid
        api[path] = item
        api[path + "/attempts"] = listing([])
    api[API + "tasks"] = listing(tasks)
    return api


def verify(browser: Browser, width: int, height: int) -> bool:
    guard = Guard()
    api = samples(guard)

    def intercept(route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        values = parse_qs(url.query)
        if request.method != "GET" or url.scheme != "http" or url.netloc != "127.0.0.1:8080":
            guard.errors["disallowed"] += 1
            route.abort()
            return
        if path.startswith("/assets/") and (asset := (BUNDLE / path[1:]).resolve()).is_relative_to(
            BUNDLE
        ):
            route.fulfill(path=asset)
        elif path in (
            "/creators",
            "/tasks",
            "/live",
            "/tasks/" + CHAPTER,
            "/tasks/" + PUBLISHED,
            "/live/" + LIVE,
            "/live/" + SOURCE,
            "/live/" + OLD,
        ):
            route.fulfill(path=BUNDLE / "index.html")
        elif path == API + "stream" or (path in api and api[path] is None):
            route.fulfill(status=204)
        elif path in api:
            data = api[path]
            if path in (API + "live-sessions", API + "tasks"):
                rows = data["items"]
                if "q" in values:
                    rows = [r for r in rows if r["id"].startswith(values["q"][0])]
                if "live_session_id" in values:
                    rows = [
                        r
                        for r in rows
                        if r["context"]["live_session_id"] == values["live_session_id"][0]
                    ]
                if "from" in values:
                    rows = [r for r in rows if r["id"] == LIVE]
                data = listing(rows)
                if path == API + "tasks":
                    data["summary"] = {
                        "active": 0,
                        "waiting": 0,
                        "attention": 0,
                        "partial": 0,
                        "completed_today": 0,
                    }
            guard.observe(path, url.query, data)
            guard.loaded[path] += 1
            route.fulfill(json=data)
        else:
            guard.errors["unmapped"] += 1
            route.abort()

    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
        accept_downloads=False,
        timezone_id="Asia/Shanghai",
    )
    try:
        ctx.route("**/*", intercept)
        ctx.route_web_socket("**/*", lambda ws: ws.close())
        page = ctx.new_page()
        page.on("pageerror", lambda _: guard.errors.update(["page_errors"]))
        page.set_default_timeout(3500)
        mark("fixture_width", width)
        good = inspect_pages(page, guard)
        for label, count in guard.errors.items():
            mark(label, count)
        return good and not guard.errors
    finally:
        ctx.close()


if __name__ == "__main__":
    if os.environ.get("CODEX_SANDBOX") == "seatbelt" or len(sys.argv) != 1:
        raise SystemExit(2)
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(
            channel="chrome",
            headless=True,
            chromium_sandbox=True,
            args=[
                "--disable-background-networking",
                "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND",
            ],
        )
        try:
            passed = all([verify(chrome, w, h) for w, h in SIZES])
        finally:
            chrome.close()
    mark("fixture_ok", passed)
    raise SystemExit(0 if passed else 1)
