"""仅用本地构建和合成接口执行浏览器检查。永远不调用真实登录入口或网络。"""

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from playwright.sync_api import Browser, Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "apps/web"
sys.path[:0] = [str(ROOT / "scripts"), str(WEB / "scripts")]
from config_status import CONFIG_STATUS_API  # type: ignore[import-not-found]  # noqa: E402
from test_finintel_login_browser import (  # noqa: E402
    API,
    ORIGIN,
    SAMPLE_TITLE,
    SIZES,
    ZONE,
    Guard,
    inspect_pages,
    mark,
    measure,
    retired_filter,
    step,
)
from test_live_lookup import line  # type: ignore[import-not-found]  # noqa: E402

BUNDLE = (WEB / "dist").resolve()


def key(prefix: str) -> str:
    return str(UUID(prefix + "-0000-4000-8000-000000000001"))


LIVE, SOURCE, OLD = (key(x) for x in ("abcd1234", "697109fc", "60f2c9e0"))
CHAPTER, PUBLISHED = (key(x) for x in ("c72f8197", "3715a0df"))
MIXED, MISSING, UNKNOWN = (key(x) for x in ("aabbcc01", "aabbcc02", "aabbcc03"))
PENDING = (MISSING, UNKNOWN)
# 这些字符串是合成 API 投影。逐页来源、末页凭据和搜索 SQL 另由服务端测试验证。
SCOPES = {
    CHAPTER: "分章整理 · 已处理 7/7 页 · 本地摘录",
    PUBLISHED: "核验后发布",
    MIXED: "分章整理 · 已处理 7/7 页 · 第 3 页使用本地摘录 · 第 5 页使用本地补引",
    MISSING: "分章整理 · 已处理 6/7 页 · 第 3 页使用本地摘录",
    UNKNOWN: "分章整理 · 已处理 6 页 · 第 3 页使用本地摘录",
}


def listing(rows: list[Any]) -> dict[str, Any]:
    return {"items": rows, "next_cursor": None, "total_count": len(rows)}


def samples(guard: Guard, fixtures: dict[str, Any]) -> dict[str, Any]:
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
        day = (guard.sample_day - timedelta(days=index)).isoformat()
        publisher = PUBLISHED if sid == SOURCE else key(f"9999000{index}")
        session: dict[str, Any] = {
            "id": sid,
            "title": SAMPLE_TITLE if sid == LIVE else "合成历史直播",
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
                "task_id": publisher,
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
        transcript = []
        for i, text in (
            (0, "先观察流入。"),
            (2, "再观察走势。"),
            (3, "注意风险。"),
            (4, "收盘复核。"),
        ):
            transcript.append(
                {
                    **line(i),
                    "text": text,
                    "raw_text": text,
                    "id": key(f"1200{index:02d}{i:02d}"),
                    "anchor_id": key(f"1300{index:02d}{i:02d}"),
                    "raw_version_id": key(f"1400{index:02d}{i:02d}"),
                }
            )
        api[path + "/transcript"] = listing(transcript)
        citations = [
            {
                field: row[field]
                for field in (
                    "anchor_id",
                    "raw_version_id",
                    "corrected_version_id",
                    "start_ms",
                    "end_ms",
                    "precision",
                    "text",
                    "raw_text",
                )
            }
            for row in transcript[:2]
        ]
        first, second = (item["anchor_id"] for item in citations)
        api[path + "/timeline"] = {
            "content_id": content,
            "version_id": key("99000000"),
            "entries": [],
            "missing_ranges": [{"start_ms": 1000, "end_ms": 2000, "reason": "ASR_MISSING"}],
        }
        api[path + "/live-summary"] = {
            "task_id": publisher,
            "session_id": sid,
            "content_id": content,
            "version": str(index + 1) * 64,
            "partial": sid == OLD,
            "simulated": False,
            "title": "下播分章汇编",
            "brief": {
                "heading": "核心摘要",
                "text": "观察流入与走势。",
                "anchor_ids": [first, second],
            },
            "sections": [
                {"heading": "资金观察｜流入方向", "text": "先观察流入。", "anchor_ids": [first]},
                {"heading": "资金观察｜盘后走势", "text": "再观察走势。", "anchor_ids": [second]},
            ],
            "citations": citations,
            "gaps": [],
            "transcribed_bps": 8000,
            "limitations": ["本地摘录"],
        }
    api[API + "live-sessions"] = listing(sessions)
    tasks = []
    for tid, scope in SCOPES.items():
        # 末页缺失的旧任务即便同场已有另一份正式报告也不能判成功。
        pending = tid in PENDING
        session = sessions[0 if tid == MISSING else 1]
        chapter = tid != PUBLISHED
        version = key("98276543")
        title = "分章整理" if chapter else "核验后发布"
        item = {
            **fixtures["taskFixture"],
            "id": tid,
            "kind": "live.summary",
            "stage": "live.summary",
            "content_id": session["content_id"],
            "state": "PARTIAL_SUCCESS" if pending else "SUCCESS",
            "progress": None if pending else 1,
            "result_version_ids": [] if chapter else [version],
            "cancel_allowed": False,
            "delete_blocker": None,
            "context": {
                "live_session_id": session["id"],
                "platform": session["platform"],
                "scope": scope,
                "content_title": "合成直播 · 待核验" if tid == MIXED else "合成直播",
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


def live_listing(rows: list[dict[str, Any]], params: dict[str, list[str]]) -> dict[str, Any]:
    query = params.get("q", [""])[0]
    if query:
        rows = [row for row in rows if row["id"].startswith(query) or row["title"] == query]
    if "from" in params and "to" in params:
        start, end = (datetime.fromisoformat(params[key][0]) for key in ("from", "to"))
        rows = [row for row in rows if start <= datetime.fromisoformat(row["detected_at"]) < end]
    return listing(rows)


def task_listing(rows: list[dict[str, Any]], params: dict[str, list[str]]) -> dict[str, Any]:
    query = params.get("q", [""])[0]
    state = {"待核验": "PARTIAL_SUCCESS", "部分完成": "PARTIAL_SUCCESS", "已完成": "SUCCESS"}.get(
        query
    )
    if state:
        rows = [row for row in rows if row["state"] == state]
    elif query:
        rows = [row for row in rows if row["id"].startswith(query)]
    if "live_session_id" in params:
        rows = [
            row for row in rows if [row["context"]["live_session_id"]] == params["live_session_id"]
        ]
    for key in ("state", "states"):
        if key in params:
            states = params[key][0].split(",")
            rows = [row for row in rows if row["state"] in states]
    if params.get("focus") == ["partial"]:
        rows = [row for row in rows if row["state"] == "PARTIAL_SUCCESS"]
    return {
        **listing(rows),
        "summary": {
            "active": 0,
            "waiting": 0,
            "attention": 0,
            "partial": sum(row["state"] == "PARTIAL_SUCCESS" for row in rows),
            "completed_today": 0,
        },
    }


def pending_search(page: Page) -> bool:
    page.goto(ORIGIN + "/tasks", wait_until="domcontentloaded")
    panel = page.get_by_role("region", name="任务列表")
    panel.get_by_role("group", name="状态筛选").get_by_role(
        "button", name="全部", exact=True
    ).click()
    mixed = panel.locator(f'a[href="/tasks/{MIXED}"]')
    mixed.get_by_text(SCOPES[MIXED], exact=True).wait_for()
    mixed.get_by_text("已完成", exact=True).wait_for()
    search = panel.get_by_label("搜索任务", exact=True)
    with page.expect_response(
        lambda res: (
            urlsplit(res.url).path == API + "tasks"
            and parse_qs(urlsplit(res.url).query).get("q") == ["待核验"]
        )
    ) as result:
        search.fill("待核验")
    rows = result.value.json()["items"]
    mixed.wait_for(state="detached")
    links = panel.locator('a[href^="/tasks/"]:visible')
    good = len(rows) == len(PENDING) and {row["id"] for row in rows} == set(PENDING)
    for tid in PENDING:
        row = panel.locator(f'a[href="/tasks/{tid}"]')
        row.get_by_text("待核验", exact=True).wait_for()
        good &= row.get_by_text(SCOPES[tid], exact=True).is_visible()
        good &= not row.get_by_text("已完成", exact=True).count()
    mark("pending_rows", links.count())
    return good and links.count() == len(PENDING) and measure(page, "pending_search")


def chapter_detail(page: Page, tid: str) -> bool:
    page.goto(ORIGIN + "/tasks/" + tid, wait_until="domcontentloaded")
    panel = page.get_by_test_id("task-detail-page")
    header = panel.locator("header").first
    header.get_by_text(SCOPES[tid], exact=True).wait_for()
    pending = tid in PENDING
    expected = "待核验" if pending else "已完成"
    unexpected = "已完成" if pending else "待核验"
    layout = measure(page, "chapter_detail")
    return (
        layout
        and header.get_by_text(expected, exact=True).is_visible()
        and not header.get_by_text(unexpected, exact=True).count()
        and not panel.get_by_text("部分完成", exact=True).count()
        and (not pending or not panel.get_by_text("7/7 页", exact=False).count())
        and (tid != UNKNOWN or not panel.get_by_text("6/6 页", exact=False).count())
    )


def verify(browser: Browser, width: int, height: int) -> bool:
    # 昨日有合成样本，今日空列表。日期按北京时间动态生成。
    guard = Guard(datetime.now(ZONE).date() - timedelta(days=1))
    # 该模块导入时用 Node 加载前端样本。纯 Python 离线单测无需启动它。
    from test_tasks_browser import fixtures  # type: ignore[import-not-found]

    api = samples(guard, fixtures)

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
            *("/tasks/" + tid for tid in SCOPES),
            "/live/" + LIVE,
            "/live/" + SOURCE,
            "/live/" + OLD,
        ):
            route.fulfill(path=BUNDLE / "index.html")
        elif path == API + "stream" or (path in api and api[path] is None):
            route.fulfill(status=204)
        elif path in api:
            data = api[path]
            if path == API + "tasks":
                data = task_listing(data["items"], values)
            elif path == API + "live-sessions":
                data = live_listing(data["items"], values)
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
        good &= step("legacy_exact", lambda: retired_filter(page, guard, "state=PARTIAL_SUCCESS"))
        good &= step("legacy_state", lambda: retired_filter(page, guard, "state=partial"))
        good &= step("legacy_focus", lambda: retired_filter(page, guard, "focus=partial"))
        good &= step("pending_search", lambda: pending_search(page))
        good &= step("mixed_sources", lambda: chapter_detail(page, MIXED))
        good &= step("missing_last_page", lambda: chapter_detail(page, MISSING))
        good &= step("unknown_page_total", lambda: chapter_detail(page, UNKNOWN))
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
