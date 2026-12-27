"""仅注入合成路由，禁止本机连接、启动浏览器或读取真实会话。"""

import os
import subprocess
import sys
from datetime import date
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlencode

import pytest
import test_finintel_login_browser as browser
from check_finintel_delivery_fixture import (
    CHAPTER,
    LIVE,
    MISSING,
    MIXED,
    OLD,
    PUBLISHED,
    SOURCE,
    UNKNOWN,
    live_listing,
    samples,
    task_listing,
)
from finintel.recording.playback import archive_playlist
from playwright.sync_api import TimeoutError as BrowserTimeout
from test_finintel_login_browser import (
    API,
    LOGIN,
    ORIGIN,
    SAMPLE_TITLE,
    Guard,
    confirmed_origin,
    day_bounds,
    history_id,
    pending_scope,
    read_after,
    readable_report,
    report_check,
    summary_task,
    valid_args,
)


def test_date_range() -> None:
    day = date(2026, 12, 27)
    params = {"from": "2026-12-26T16:00:00Z", "to": "2026-12-28T00:00:00+08:00"}
    assert day_bounds(urlencode(params), day)
    for patch in ({"from": ""}, {"from": "2026-12-27T00:00:00"}, {"to": "2026-12-28T00:00:00Z"}):
        assert not day_bounds(urlencode(params | patch), day)
    assert not day_bounds(urlencode(params) + "&from=bad", day)


def test_optional_report() -> None:
    assert report_check(False, False)
    assert report_check(False, True)
    assert report_check(True, True)
    assert not report_check(True, False)


def fake(url: str, method: str = "GET") -> MagicMock:
    route = MagicMock()
    route.request.url = url
    route.request.method = method
    route.request.resource_type = "fetch"
    route.fetch.return_value.status = 200
    return route


@pytest.mark.parametrize(
    ("url", "method"),
    [
        ("https://example.invalid/", "GET"),
        ("http://user@127.0.0.1:8080/", "GET"),
        (ORIGIN + LOGIN, "POST"),
        (ORIGIN + API + "session/logout", "POST"),
        (ORIGIN + API + "tasks", "POST"),
        (ORIGIN + API + "live-sessions/x/playback/y", "GET"),
        (ORIGIN + API + "accounts/x/avatar", "GET"),
        (ORIGIN + API + "auth-sessions/verification", "GET"),
        (ORIGIN + API + "credentials/douyin/recheck", "POST"),
        (ORIGIN + API + "not-listed", "GET"),
    ],
)
def test_denied(url: str, method: str) -> None:
    route = fake(url, method)
    Guard().route(route)
    route.fetch.assert_not_called()
    route.abort.assert_called_once()


def test_redirect_and_single_login() -> None:
    guard = Guard()
    guard.allow_login = True
    route = fake(ORIGIN + LOGIN, "POST")
    route.fetch.return_value.status = 307
    guard.route(route)
    guard.route(route)
    route.fetch.assert_called_once_with(max_redirects=0, timeout=8000)
    route.fulfill.assert_not_called()
    assert guard.errors["writes_blocked"] == 1
    assert guard.errors["redirects_blocked"] == 1


@pytest.mark.parametrize("phase", ["fetch", "fulfill"])
def test_failed_route_never_exposes_arguments(phase: str) -> None:
    guard = Guard()
    route = fake(ORIGIN + API + "live-sessions?cursor=private")
    route.fetch.return_value.json.return_value = {"items": []}
    getattr(route, phase).side_effect = RuntimeError("private net::ERR_ABORTED")
    guard.route(route)
    assert guard.errors["request_errors"] == 1
    assert guard.errors[f"failed_live_list_{phase}_aborted"] == 1
    assert "private" not in str(guard.errors)


def test_empty_today_and_previous_day_require_matching_session_and_delivered_version(
    api: dict[str, Any],
) -> None:
    guard = Guard(date(2026, 12, 27))
    guard.day = guard.list_day = date(2026, 12, 28)
    session = "12345678-1111-4222-8333-012345678901"
    row = {
        "id": session,
        "title": SAMPLE_TITLE,
        "creator_id": "12345678-1111-4222-8333-012345678903",
        "content_id": "12345678-1111-4222-8333-012345678902",
        "creator_name": "申明辉",
        "session_state": "CLOSED",
        "platform": "bilibili",
        "detected_at": "2026-12-26T16:00:00Z",
        "ended_at": "2026-12-27T00:05:00Z",
    }
    path = API + "live-sessions"
    params = {"from": "2026-12-26T16:00:00Z", "to": "2026-12-27T16:00:00Z"}
    query = urlencode(params | {"q": SAMPLE_TITLE})
    today = {"from": "2026-12-27T16:00:00Z", "to": "2026-12-28T16:00:00Z"}
    assert not live_listing([row], {k: [v] for k, v in today.items()})["items"]
    guard.observe(path, urlencode(today), {"items": []})
    assert guard.scoped
    assert guard.in_range
    assert not guard.scoped_ids
    guard.observe(path, query, {"items": [row]})
    assert not bool(guard.target)
    guard.list_day = guard.sample_day
    guard.observe(path, urlencode(params), {"items": [row]})
    assert not bool(guard.target)
    guard.observe(path, query, {"items": [row], "next_cursor": "more"})
    assert not bool(guard.target)
    guard.observe(path, query, {"items": [row, row]})
    assert not bool(guard.target)
    guard.observe(path, query, {"items": [row | {"detected_at": "2026-12-26T15:59:59Z"}]})
    assert guard.scoped
    assert not bool(guard.in_range)
    assert not bool(guard.target)
    for patch in (
        {"title": SAMPLE_TITLE + "其他"},
        {"platform": "douyin"},
        {"ended_at": "2026-12-27T08:00:00"},
        {"started_at": "2026-12-26T15:59:59Z"},
        {"creator_name": "其他"},
        {"session_state": "FINALIZING"},
        {"ended_at": "2026-12-27T16:00:00Z"},
    ):
        guard.observe(path, query, {"items": [row | patch]})
        assert not bool(guard.target)
    guard.observe(path, query, {"items": [row]})
    assert guard.target == session
    assert guard.in_range
    detail = row | {"analysis_progress": {"summary_state": "READY", "task_id": PUBLISHED}}
    for patch in (
        {"creator_id": LIVE},
        {"content_id": SOURCE},
        {"title": "其他"},
        {"session_state": "ACTIVE"},
    ):
        guard.observe(path + "/" + session, "", detail | patch)
        assert not bool(guard.target_verified)
    guard.observe(path + "/" + session, "", detail)
    assert guard.target_verified
    assert not bool(guard.report_stage)
    summary_path = API + "contents/" + row["content_id"] + "/live-summary"
    original = api[API + "live-sessions/" + SOURCE]
    summary = api[API + "contents/" + original["content_id"] + "/live-summary"] | {
        "content_id": row["content_id"],
        "session_id": session,
    }
    for change in (
        {"task_id": CHAPTER},
        {"content_id": "different"},
        {"version": ""},
        {"sections": None},
        {"sections": [{"text": "  "}], "brief": {"text": " "}},
        {"version": " "},
        {"session_id": OLD},
    ):
        guard.observe(summary_path, "", summary | change)
        assert not bool(guard.summary_readable)
    guard.observe(summary_path, "", summary)
    assert guard.summary_readable
    guard.observe(
        path + "/" + session, "", detail | {"stage_health": [{"kind": "live.partial_report"}]}
    )
    assert guard.report_stage
    assert guard.summary_readable
    guard.observe(
        path + "/" + session,
        "",
        detail | {"analysis_progress": {"summary_state": "READY", "task_id": "new"}},
    )
    assert not bool(guard.summary_readable)
    guard.observe(summary_path, "", summary)
    assert not bool(guard.summary_readable)


def test_scope_and_filtered_items() -> None:
    guard = Guard()
    guard.target = "synthetic"
    path = API + "tasks"
    guard.check_pending = True
    guard.observe(path, "live_session_id=synthetic&focus=partial", {"items": []})
    assert guard.pending_queries == 1
    assert guard.pending_mismatches == 0
    guard.check_pending = False
    guard.observe(path, "states=SUCCESS", {"items": [{"state": "FAILED"}]})
    assert not bool(guard.completed_rows_valid)
    guard.observe(path, "states=SUCCESS", {"items": [{"state": "SUCCESS"}]})
    assert guard.completed_rows_valid


@pytest.mark.parametrize(
    "condition",
    [
        {"state": ["PARTIAL_SUCCESS"]},
        {"states": ["PARTIAL_SUCCESS"]},
        {"focus": ["partial"]},
        {"state": ["PARTIAL_SUCCESS"], "focus": ["partial"]},
    ],
)
def test_pending_scope_preserves_exact_intersection(condition: dict[str, list[str]]) -> None:
    params = {"live_session_id": [LIVE], **condition}
    assert pending_scope(params, LIVE)
    assert not pending_scope(params, SOURCE)
    assert not pending_scope(params | {"states": ["PARTIAL_SUCCESS,SUCCESS"]}, LIVE)
    assert not pending_scope(params | {"focus": ["partial", "attention"]}, LIVE)


def test_pending_scope_cannot_expand_or_cross_sessions() -> None:
    guard = Guard()
    guard.target = LIVE
    guard.check_pending = True
    scope = "live_session_id=" + LIVE
    old = {"live_session_id": [LIVE], "state": ["partial"]}
    assert pending_scope(old, LIVE, link=True)
    assert not pending_scope(old, LIVE)
    row = {"state": "PARTIAL_SUCCESS", "context": {"live_session_id": LIVE}}
    for query, rows in (
        (scope, []),
        ("state=PARTIAL_SUCCESS", []),
        (scope + "&focus=partial", [row | {"state": "SUCCESS"}]),
        (scope + "&focus=partial", [row | {"context": {"live_session_id": SOURCE}}]),
    ):
        guard.observe(API + "tasks", query, {"items": rows})
    guard.observe(API + "tasks", scope + "&state=PARTIAL_SUCCESS", {"items": [row]})
    assert guard.pending_queries == 5
    assert guard.pending_mismatches == 4


@pytest.fixture
def api() -> dict[str, Any]:
    templates = (
        "taskFixture",
        "sessionFixture",
        "healthFixture",
        "snapshotFixture",
        "credentialPageFixture",
    )
    return samples(Guard(), {key: {} for key in templates})


def test_synthetic_task_projection_and_search(api: dict[str, Any]) -> None:
    rows = api[API + "tasks"]["items"]

    def ids(**params: str) -> set[str]:
        data = task_listing(rows, {k: [v] for k, v in params.items()})
        return {item["id"] for item in data["items"]}

    assert ids(q="待核验") == ids(q="部分完成") == {MISSING, UNKNOWN}
    assert ids(q="已完成") == ids(states="SUCCESS") == {CHAPTER, PUBLISHED, MIXED}
    assert ids(q="待核验", states="SUCCESS") == set()
    assert ids(live_session_id=LIVE, focus="partial") == {MISSING}
    assert ids(live_session_id=SOURCE, state="PARTIAL_SUCCESS") == {UNKNOWN}
    assert ids(q=CHAPTER[:8]) == {CHAPTER}
    mixed = api[API + "tasks/" + MIXED]["context"]
    assert "待核验" in mixed["content_title"]
    assert "7/7 页" in mixed["scope"]
    assert "第 3 页使用本地摘录" in mixed["scope"]
    assert "第 5 页使用本地补引" in mixed["scope"]
    for tid in (MISSING, UNKNOWN):
        task = api[API + "tasks/" + tid]
        assert task["state"] == "PARTIAL_SUCCESS"
        assert not task["result_version_ids"]
        assert task["context"]["result_detail"]["version_id"] is None
        scope = task["context"]["scope"]
        if tid == MISSING:
            assert "6/7 页" in scope
        else:
            assert "已处理 6 页" in scope
            assert "/" not in scope


def test_unavailable_history_does_not_navigate_or_disclose(
    capsys: pytest.CaptureFixture[str],
) -> None:
    page = MagicMock()
    page.evaluate.return_value = None
    assert not summary_task(page, Guard(), False)
    page.goto.assert_not_called()
    assert capsys.readouterr().out.splitlines() == [
        "historical_task_found=False",
        "published_sample_unavailable=True",
    ]


@pytest.mark.parametrize(
    ("current", "replaced", "accepted"),
    [(True, False, True), (False, True, False), (True, True, False), (False, False, False)],
)
def test_only_current_publication_passes(current: bool, replaced: bool, accepted: bool) -> None:
    origin = MagicMock()

    def locate(label: object, *, exact: bool = False) -> MagicMock:
        item = MagicMock()
        item.is_visible.return_value = (
            current if exact and label == "当前总结由这项任务发布。" else replaced
        )
        return item

    origin.get_by_text.side_effect = locate
    assert confirmed_origin(origin) is accepted


@pytest.mark.parametrize(
    ("args", "terminal", "allowed"),
    [
        (["--sample-day", "2026-12-27"], True, True),
        (["--sample-day", "2026-12-27"], False, False),
        (["--sample-day", "2026-12-26"], True, False),
        (["--sample-day", "2026-12-27", "extra"], True, False),
        (["--password", "synthetic"], True, False),
        (["--preflight"], False, True),
        ([], False, False),
    ],
)
def test_login_arguments(args: list[str], terminal: bool, allowed: bool) -> None:
    assert valid_args(args, terminal=terminal) is allowed


@pytest.mark.parametrize("sid", [LIVE, SOURCE, OLD])
def test_each_report_uses_its_own_transcript(api: dict[str, Any], sid: str) -> None:
    session = api[API + "live-sessions/" + sid]
    path = API + "contents/" + session["content_id"]
    report = api[path + "/live-summary"]
    assert readable_report(report)
    assert report["task_id"] == session["analysis_progress"]["task_id"]
    transcript = {row["anchor_id"]: row for row in api[path + "/transcript"]["items"]}
    for citation in report["citations"]:
        evidence = transcript[citation["anchor_id"]]
        assert all(evidence[key] == value for key, value in citation.items())


@pytest.mark.parametrize(
    "damage",
    [
        "only_brief",
        "no_citations",
        "duplicate",
        "unmatched",
        "no_title",
        "empty_brief",
        "empty_section",
        "no_heading",
        "no_anchors",
        "foreign_brief",
        "foreign_section",
        "no_raw",
        "no_text",
        "invalid_range",
        "invalid_gap",
        "no_task",
        "simulated",
        "bad_rate",
    ],
)
def test_incomplete_reports_rejected_without_disclosure(
    api: dict[str, Any], damage: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def report_of(sid: str) -> dict[str, Any]:
        content = api[API + "live-sessions/" + sid]["content_id"]
        return dict(api[API + "contents/" + content + "/live-summary"])

    report = report_of(SOURCE)
    foreign = report_of(LIVE)["citations"][0]["anchor_id"]
    citation = report["citations"][0]
    section = report["sections"][0]
    match damage:
        case "only_brief":
            report["sections"] = []
        case "no_citations":
            report["citations"] = []
        case "duplicate":
            report["citations"].append(citation)
        case "unmatched":
            for item in report["sections"]:
                item["text"] = "此段含未匹配的数字，请查看下方引用。"
        case "no_title":
            report["title"] = " "
        case "empty_brief":
            report["brief"]["text"] = " "
        case "empty_section":
            section["text"] = " "
        case "no_heading":
            section["heading"] = " "
        case "no_anchors":
            section["anchor_ids"] = []
        case "foreign_brief":
            report["brief"]["anchor_ids"] = [foreign]
        case "foreign_section":
            section["anchor_ids"] = [foreign]
        case "no_raw":
            citation["raw_text"] = " "
        case "no_text":
            citation["text"] = " "
        case "invalid_range":
            citation["start_ms"] = citation["end_ms"]
        case "invalid_gap":
            report["gaps"] = [
                {"start_ms": 2, "end_ms": 1, "precision": "SEGMENT", "reason": "ASR_MISSING"}
            ]
        case "no_task":
            report["task_id"] = None
        case "simulated":
            report["simulated"] = True
        case "bad_rate":
            report["transcribed_bps"] = True
    assert not readable_report(report)
    output = capsys.readouterr()
    assert not output.out
    assert not output.err


@pytest.mark.parametrize("detail_first", [True, False])
def test_historical_reports_require_matching_source_and_fresh_body(
    api: dict[str, Any], detail_first: bool
) -> None:
    guard = Guard()
    detail = API + "live-sessions/" + SOURCE
    path = API + "contents/" + api[detail]["content_id"] + "/live-summary"
    for key in (detail, path) if detail_first else (path, detail):
        guard.observe(key, "", api[key])
    assert guard.report_matches(SOURCE, publisher=PUBLISHED)
    assert guard.report_matches(SOURCE, chapter=CHAPTER)
    assert not guard.report_matches(OLD)
    assert not guard.report_matches(SOURCE, chapter=PUBLISHED)
    assert not guard.report_matches(SOURCE, publisher=CHAPTER)
    changes: tuple[dict[str, object], ...] = (
        {"sections": []},
        {"session_id": OLD},
        {"task_id": CHAPTER},
        {"content_id": LIVE},
    )
    for change in changes:
        guard.observe(path, "", api[path] | change)
        assert not guard.report_matches(SOURCE)
    guard.observe(path, "", api[path])
    missing = fake(ORIGIN + path)
    missing.fetch.return_value.status = 204
    guard.route(missing)
    assert not guard.report_matches(SOURCE)
    guard.observe(path, "", api[path])
    hidden = fake(ORIGIN + detail)
    hidden.fetch.return_value.status = 404
    guard.route(hidden)
    assert not guard.report_matches(SOURCE)
    guard.observe(detail, "", api[detail])
    assert not guard.report_matches(SOURCE)
    guard.observe(path, "", api[path])
    assert guard.report_matches(SOURCE)
    guard.clear_reports()
    assert not guard.report_matches(SOURCE)


@pytest.mark.parametrize(
    ("route_name", "params", "category"),
    [
        ("live-sessions", "from=private&to=private", "live_day"),
        ("live-sessions", "from=private&to=private&q=private", "live_day_search"),
        ("live-sessions", "limit=3&q=private", "live_lookup"),
        ("live-sessions", "cursor=private", "live_cursor"),
        ("tasks", "include_summary=true", "tasks_list"),
        ("tasks", "live_session_id=private&focus=partial", "tasks_pending"),
        ("tasks", "live_session_id=private", "tasks_live"),
        ("tasks", "states=SUCCESS", "tasks_filter"),
        ("tasks", "limit=3&q=private", "tasks_lookup"),
        ("tasks", "cursor=private", "tasks_cursor"),
        ("tasks/" + SOURCE, "", "task_detail"),
        ("tasks/" + SOURCE + "/attempts", "", "task_attempts"),
    ],
)
def test_read_timeouts_keep_budget_and_never_expose_params(
    route_name: str, params: str, category: str, capsys: pytest.CaptureFixture[str]
) -> None:
    guard = Guard()
    route = fake(ORIGIN + API + route_name + "?" + params)
    route.fetch.side_effect = RuntimeError("Timeout 8000 private")
    guard.route(route)
    route.fetch.assert_called_once_with(max_redirects=0, timeout=8000)
    route.abort.assert_called_once()
    assert guard.errors["request_errors"] == 1
    assert guard.active_reads == 0
    output = capsys.readouterr().out
    assert f"read_1_{category}_fetch_timeout_ms=" in output
    assert "private" not in output
    assert SOURCE not in output


@pytest.mark.parametrize("status", [200, 503, None])
def test_new_read_only_accepts_its_own_response(status: int | None) -> None:
    page = MagicMock()
    path = API + "live-sessions"
    request = page.expect_request.return_value.__enter__.return_value.value
    request.response.return_value = MagicMock(status=status) if status else None

    def action() -> None:
        matches = page.expect_request.call_args.args[0]
        assert not matches(fake(ORIGIN + path + "?q=old").request)
        assert not matches(fake(ORIGIN + API + "tasks?q=new").request)
        assert not matches(fake("https://example.invalid" + path + "?q=new").request)
        assert not matches(fake(ORIGIN + path + "?q=new", "POST").request)
        assert matches(fake(ORIGIN + path + "?q=new").request)

    assert read_after(page, "sample_day", path, action, lambda q: q == "q=new") is (status == 200)
    request.response.assert_called_once()


@pytest.mark.parametrize("pending", [True, False])
def test_legacy_observation_uses_request_start_not_completion(pending: bool) -> None:
    guard = Guard()
    guard.check_pending = pending
    guard.target = LIVE
    route = fake(ORIGIN + API + "tasks?include_summary=true")

    def finish(**kwargs: object) -> MagicMock:
        guard.check_pending = not pending
        response = MagicMock(status=200)
        response.json.return_value = {"items": []}
        return response

    route.fetch.side_effect = finish
    guard.route(route)
    assert guard.pending_queries == int(pending)
    assert guard.pending_mismatches == int(pending)
    assert not guard.errors


@pytest.mark.parametrize(
    "reason",
    ["paged", "ambiguous", "missing", "unbound", "source_paged", "source_mismatch", "private"],
)
def test_history_lookup_fails_closed_and_logs_only_fixed_reasons(
    reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    page = MagicMock()
    page.evaluate.return_value = reason
    assert not history_id(page, CHAPTER[:8], SOURCE[:8])
    output = capsys.readouterr().out
    assert "private" not in output
    if reason != "private":
        assert output == f"history_{reason}=True\n"


@pytest.mark.parametrize(
    ("args", "terminal", "ok"),
    [
        (["--sample-day", "2026-12-27", "--local-media-preload"], True, True),
        (["--sample-day", "2026-12-27", "--local-media-preload"], False, False),
        (["--local-media-preload"], True, False),
        (["--preflight", "--local-media-preload"], True, False),
        (["--sample-day", "2026-12-28", "--local-media-preload"], True, False),
    ],
)
def test_preload_opt_in_only(args: list[str], terminal: bool, ok: bool) -> None:
    assert valid_args(args, terminal=terminal) is ok


def media_guard(api: dict[str, Any], sid: str, *, enabled: bool = True) -> Guard:
    guard = Guard(browser.AUTHORIZED_SAMPLE, preload=enabled)
    guard.list_day = guard.sample_day
    guard.session = guard.logged = True
    page = MagicMock()
    guard.media.page = page
    page.main_frame.url = ORIGIN + "/live/" + sid
    page.main_frame.evaluate.return_value = True
    path = API + "live-sessions/" + sid
    row = api[path]
    if sid == LIVE:
        row["detected_at"] = row["started_at"] = "2026-12-27T12:00:00+08:00"
        row["ended_at"] = "2026-12-27T12:00:05+08:00"
        query = urlencode(
            {
                "q": SAMPLE_TITLE,
                "from": "2026-12-27T00:00:00+08:00",
                "to": "2026-12-28T00:00:00+08:00",
            }
        )
        guard.observe(API + "live-sessions", query, {"items": [row]})
    else:
        page.evaluate.return_value = [CHAPTER if sid == SOURCE else OLD, row]
        assert history_id(
            page,
            CHAPTER[:8] if sid == SOURCE else OLD[:8],
            SOURCE[:8] if sid == SOURCE else "",
            guard=guard,
        )
    guard.observe(path, "", row)
    index = api[path + "/playback"]
    index["items"] = [
        {"kind": "VIDEO", "segment_id": key, "start_ms": n * 2000, "end_ms": (n + 1) * 2000}
        for n, key in enumerate((MIXED, MISSING))
    ]
    guard.observe(path + "/playback", "", index)
    return guard


def player(guard: Guard, sid: str, suffix: str) -> MagicMock:
    route = fake(ORIGIN + API + "live-sessions/" + sid + "/" + suffix)
    assert guard.media.page is not None
    route.request.frame = guard.media.page.main_frame
    route.request.is_navigation_request.return_value = False
    route.request.redirected_from = None
    response = route.fetch.return_value
    if suffix.endswith("m3u8"):
        response.headers = {"content-type": "application/vnd.apple.mpegurl"}
        assert guard.media.index is not None
        response.body.return_value = archive_playlist(tuple(guard.media.index.items))
    else:
        response.headers = {
            "content-type": "video/mp2t" if suffix.endswith(".ts") else "video/mp4",
            "content-length": "1",
        }
    return route


PLAYLIST = f"archive-hls/{MIXED}/index.m3u8"
PART = f"archive-hls/{MIXED}/0.ts"
CLIP = f"playback/{MIXED}"


@pytest.fixture
def idle(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    check = MagicMock(return_value=True)
    monkeypatch.setattr(browser, "preload_ready", check)
    return check


@pytest.mark.parametrize("sid", [LIVE, SOURCE, OLD])
def test_default_does_not_derive_or_open_historical_media(
    api: dict[str, Any], idle: MagicMock, sid: str
) -> None:
    guard = media_guard(api, sid, enabled=False)
    for suffix in (PLAYLIST, PART, CLIP):
        route = player(guard, sid, suffix)
        guard.route(route)
        assert route.fetch.called is (sid == LIVE and suffix == PLAYLIST)
    idle.assert_not_called()
    assert guard.denied["archive_part"] == guard.denied["derived_clip"] == 1


@pytest.mark.parametrize("sid", [LIVE, SOURCE, OLD])
def test_only_native_current_player_and_registered_segments(
    api: dict[str, Any], idle: MagicMock, sid: str, capsys: pytest.CaptureFixture[str]
) -> None:
    guard = media_guard(api, sid)
    for suffix in (PLAYLIST, PART, CLIP):
        route = player(guard, sid, suffix)
        if suffix == CLIP:
            route.fetch.return_value.status = 206
        guard.route(route)
        route.fetch.assert_called_once_with(timeout=8000, max_redirects=0)
        route.fulfill.assert_called_once_with(response=route.fetch.return_value)
        route.fetch.return_value.dispose.assert_called_once()
        if suffix != PLAYLIST:
            route.fetch.return_value.body.assert_not_called()
    assert guard.media.delivered == {sid}
    assert not guard.errors
    assert idle.call_count == guard.media.count == 3
    out = capsys.readouterr().out
    assert sid not in out
    assert MIXED not in out
    assert "EXTM3U" not in out


@pytest.mark.parametrize(
    "damage",
    [
        "identity",
        "unbound",
        "hidden",
        "live",
        "recording",
        "wrong_ended",
        "ended_missing",
        "no_auth",
        "other_session",
        "live_index",
        "wrong_index",
        "other_segment",
        "not_anchor",
        "no_playlist",
        "bad_sequence",
        "query",
        "post",
        "redirect",
        "link",
        "frame",
        "wrong_page",
        "not_player",
        "limit",
        "gate",
        "foreign",
        "new_sample",
        "no_metadata",
        "no_detail",
    ],
)
def test_preload_denies_without_proof(api: dict[str, Any], idle: MagicMock, damage: str) -> None:
    guard = media_guard(api, SOURCE)
    path = API + "live-sessions/" + SOURCE
    row = api[path]
    index = api[path + "/playback"]
    route = player(guard, SOURCE, CLIP)
    match damage:
        case "identity":
            guard.observe(path, "", row | {"creator_id": LIVE})
        case "unbound":
            guard.observe(path, "", row | {"content_id": LIVE})
        case "hidden":
            hidden = fake(ORIGIN + path)
            hidden.fetch.return_value.status = 404
            guard.route(hidden)
        case "live":
            guard.observe(path, "", row | {"session_state": "ACTIVE"})
        case "recording":
            guard.observe(path, "", row | {"recording_state": "RECORDING"})
        case "wrong_ended":
            guard.observe(path, "", row | {"ended_at": "2026-12-12T00:00:00Z"})
        case "ended_missing":
            guard.observe(path, "", row | {"ended_at": None})
        case "no_auth":
            guard.logged = False
        case "other_session":
            route = player(guard, LIVE, CLIP)
        case "live_index":
            guard.observe(path + "/playback", "", index | {"live": {}})
        case "wrong_index":
            guard.observe(path + "/playback", "", index | {"session_id": OLD})
        case "other_segment":
            route = player(guard, SOURCE, "playback/" + UNKNOWN)
        case "not_anchor":
            route = player(guard, SOURCE, PLAYLIST.replace(MIXED, MISSING))
        case "no_playlist":
            route = player(guard, SOURCE, PART)
        case "bad_sequence":
            guard.media.playlists.add(MIXED)
            route = player(guard, SOURCE, PART.replace("0.ts", "2.ts"))
        case "query":
            route.request.url += "?secret=private"
        case "post":
            route.request.method = "POST"
        case "redirect":
            route.request.redirected_from = MagicMock()
        case "link":
            route.request.is_navigation_request.return_value = True
        case "frame":
            route.request.frame = MagicMock()
        case "wrong_page":
            route.request.frame.url = ORIGIN + "/live/" + OLD
        case "not_player":
            route.request.frame.evaluate.return_value = False
        case "limit":
            guard.media.count = browser.MEDIA_LIMIT
        case "gate":
            idle.return_value = False
        case "foreign":
            route.request.url = route.request.url.replace(ORIGIN, "https://example.invalid")
        case "new_sample":
            guard.media.select(SOURCE[:8], row | {"content_id": LIVE})
            guard.observe(path, "", row | {"content_id": LIVE})
            guard.observe(path + "/playback", "", index)
        case "no_metadata":
            guard.media.index = None
        case "no_detail":
            guard.media.verified = False
    guard.route(route)
    route.fetch.assert_not_called()
    route.abort.assert_called_once()
    assert set(guard.errors) - {"reads_blocked"}
    if damage in {"gate", "limit"}:
        assert guard.media.stopped
        idle.return_value = True
        again = player(guard, SOURCE, CLIP)
        guard.route(again)
        again.fetch.assert_not_called()


@pytest.mark.parametrize(
    "damage", ["remote_playlist", "redirect", "empty", "wrong_type", "http", "disposed"]
)
def test_preload_failure_never_passes(api: dict[str, Any], idle: MagicMock, damage: str) -> None:
    guard = media_guard(api, OLD)
    route = player(guard, OLD, PLAYLIST if damage == "remote_playlist" else CLIP)
    response = route.fetch.return_value
    match damage:
        case "remote_playlist":
            response.body.return_value = b"#EXTM3U\nhttps://example.invalid"
        case "redirect":
            response.status = 302
        case "empty":
            response.headers["content-length"] = "0"
        case "wrong_type":
            response.headers["content-type"] = "text/html"
        case "http":
            response.status = 403
        case "disposed":
            route.fetch.side_effect = RuntimeError("Request context disposed")
    guard.route(route)
    assert not guard.media.delivered
    assert not guard.media.playlists
    assert set(guard.errors) - {"reads_blocked"}
    if damage != "http":
        route.fulfill.assert_not_called()


@pytest.mark.parametrize("mode", ["ok", "busy", "memory", "protected", "not_master"])
def test_gate_fails_closed_no_terminal_or_live_docker(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "getloadavg", lambda: (99 if mode == "busy" else 0, 0, 0))
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    calls = []

    def command(cmd: tuple[str, ...], **kwargs: Any) -> MagicMock:
        assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
        calls.append(cmd)
        if cmd[0] == "/usr/bin/memory_pressure":
            return MagicMock(
                stdout=b"free percentage: 3%" if mode == "memory" else b"free percentage: 58%"
            )
        if cmd[0] == "/usr/bin/git":
            return MagicMock(stdout=b"test" if mode == "not_master" else b"master\n")
        assert cmd[1:] == ("-IB", "scripts/check_live_recovery.py", "--service", "collector")
        if mode == "protected":
            raise subprocess.CalledProcessError(2, cmd)
        return MagicMock(stdout=b"")

    monkeypatch.setattr(subprocess, "run", command)
    assert browser.preload_ready() is (mode == "ok")
    assert any("collector" in c for c in calls) is (mode in {"ok", "protected"})


def test_close_waits_for_handlers_and_preserves_real_disposed() -> None:
    guard = Guard()
    ctx, page = MagicMock(), MagicMock()
    page.is_closed.return_value = False
    ctx.pages = []
    guard.active_reads = 1
    events = []

    def tick(_: int) -> None:
        events.append("tick")
        if len(events) == 2:
            guard.active_reads = 0
            route = fake(ORIGIN + API + "live-sessions/" + LIVE)
            route.fetch.side_effect = RuntimeError("Request context disposed")
            guard.route(route)

    page.wait_for_timeout.side_effect = tick
    page.close.side_effect = lambda: events.append("page")
    ctx.unroute_all.side_effect = lambda **kw: events.append(kw["behavior"])
    ctx.close.side_effect = lambda: events.append("context")
    browser.close_context(ctx, page, guard)
    assert events == ["tick", "tick", "tick", "page", "wait", "context"]
    assert guard.errors["request_errors"] == guard.errors["failed_live_detail_fetch_disposed"] == 1


def test_drain_timeout_still_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = Guard()
    guard.active_reads = 1
    monkeypatch.setattr(browser, "monotonic", MagicMock(side_effect=[0, 0, 20]))
    assert not browser.drain_reads(MagicMock(), guard)
    assert guard.errors["failed_drain_timeout"] == 1


@pytest.mark.parametrize(
    ("delivered", "status", "ready"),
    [
        (True, "ready", True),
        (False, "ready", False),
        (True, "error", False),
        (True, "timeout", False),
    ],
)
def test_native_metadata_and_response_both_required(
    api: dict[str, Any], delivered: bool, status: str, ready: bool
) -> None:
    guard = media_guard(api, OLD)
    page = MagicMock()
    if delivered:
        guard.media.delivered.add(OLD)
    if status == "timeout":
        page.wait_for_function.side_effect = BrowserTimeout("private")
    else:
        page.wait_for_function.return_value.json_value.return_value = status
    assert browser.player_ready(page, guard, OLD) is ready
    page.evaluate.assert_not_called()


@pytest.mark.parametrize("phase", ["during_check", "during_fetch"])
def test_changed_scope_never_reuses_preload(
    api: dict[str, Any], idle: MagicMock, phase: str
) -> None:
    guard = media_guard(api, SOURCE)
    route = player(guard, SOURCE, CLIP)

    def switch(*args: object, **kwargs: object) -> Any:
        guard.clear_reports()
        return True if phase == "during_check" else route.fetch.return_value

    if phase == "during_check":
        route.request.frame.evaluate.side_effect = switch
    else:
        route.fetch.side_effect = switch
    guard.route(route)
    assert route.fetch.called is (phase == "during_fetch")
    route.fulfill.assert_not_called()
    assert not guard.media.delivered
    assert set(guard.errors) - {"reads_blocked"}


@pytest.mark.parametrize(
    ("message", "tags"),
    [
        ("视频加载失败，请检查登录状态或文件是否可用。", {"media", "clip_failed"}),
        ("视频加载失败，请检查网络连接后重试。", {"media", "clip_failed", "clip_network"}),
        ("视频解码失败，请检查录像文件或更换浏览器。", {"media", "clip_failed", "clip_decode"}),
        (
            "视频加载失败，录像暂不可用或浏览器不支持该格式。",
            {"media", "clip_failed", "clip_format"},
        ),
        ("视频加载失败，请重试。", {"media", "clip_failed"}),
        ("登录已失效，请重新登录后播放。", {"media", "playback_access", "playback_login"}),
        ("当前无权播放，请检查登录状态。", {"media", "playback_access", "playback_forbidden"}),
        ("录像已过期，无法播放。", {"media", "playback_expired"}),
        ("浏览器不支持 HLS 播放，请使用支持媒体扩展的浏览器。", {"media", "playback_unsupported"}),
        ("直播源暂不可用，新的直播片段就绪后将自动重试。", {"media", "stream_unavailable"}),
        ("当前直播片段暂不可用，请稍后重试。", {"media", "stream_unavailable"}),
        ("录像索引读取失败", {"media", "playback_index"}),
        ("后续分片加载失败", {"transcript"}),
        ("平台登录已失效", set()),
        ("总结与当前场次不匹配。", {"summary"}),
        ("未知告警不得展示原文", set()),
    ],
)
def test_alert_classification_still_fails(
    message: str, tags: set[str], capsys: pytest.CaptureFixture[str]
) -> None:
    page = MagicMock()
    page.evaluate.return_value = 0
    nodes = page.locator.return_value
    nodes.count.return_value = 1
    nodes.evaluate.return_value = 0
    nodes.filter.side_effect = lambda has_text: MagicMock(
        count=lambda: int(bool(has_text.search(message)))
    )
    assert not browser.measure(page, "detail")
    out = capsys.readouterr().out
    categories = {
        "media",
        "clip_failed",
        "clip_network",
        "clip_decode",
        "clip_format",
        "playback_access",
        "playback_login",
        "playback_forbidden",
        "playback_expired",
        "playback_unsupported",
        "stream_unavailable",
        "playback_index",
        "transcript",
        "summary",
    }
    assert {tag for tag in categories if f"detail_alert_{tag}=1" in out} == tags
    assert message not in out


@pytest.mark.parametrize(
    ("cached", "status", "ok"),
    [(True, None, True), (False, 200, True), (False, 503, False), (False, None, False)],
)
def test_summary_waits_for_same_session_without_click_retry(
    cached: bool, status: int | None, ok: bool
) -> None:
    guard = Guard()
    page, cta = MagicMock(), MagicMock()
    guard.active_reads = 1
    guard.releases[SOURCE if cached else OLD] = ("summary", PUBLISHED)
    request = page.expect_request.return_value.__enter__.return_value.value
    request.response.return_value = MagicMock(status=status) if status else None

    def tick(_: int) -> None:
        guard.active_reads = 0

    def click() -> None:
        assert guard.active_reads == 0
        guard.active_reads = 1
        if not cached:
            matches = page.expect_request.call_args.args[0]
            assert not matches(fake(ORIGIN + API + "live-sessions/" + OLD).request)
            assert matches(fake(ORIGIN + API + "live-sessions/" + SOURCE).request)

    page.wait_for_timeout.side_effect = tick
    cta.click.side_effect = click
    assert browser.follow_summary(page, guard, SOURCE, cta) is ok
    cta.click.assert_called_once()
    assert request.response.call_count == int(not cached)
    if ok:
        assert guard.active_reads == 0


@pytest.mark.parametrize(("load", "delay"), [(2, 3000), (7, 12000)])
def test_idle_document_is_one_shot_and_not_an_api(
    monkeypatch: pytest.MonkeyPatch, load: int, delay: int
) -> None:
    monkeypatch.setattr(os, "getloadavg", lambda: (load, 0, 0))
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    page = MagicMock()
    guard = Guard(browser.AUTHORIZED_SAMPLE, preload=True)
    page.url = ORIGIN + "/__finintel_smoke_idle__"
    assert browser.separate_sample(page, guard)
    page.goto.assert_called_once_with(page.url, wait_until="domcontentloaded")
    assert page.route.call_args.kwargs == {"times": 1}
    url, handler = page.route.call_args.args
    assert url == page.url
    assert [c.args[0] for c in page.wait_for_timeout.call_args_list if c.args[0] > 75] == [delay]
    for target in (url, ORIGIN + API + "live-sessions", "https://example.invalid/"):
        route = fake(target)
        route.request.frame = page.main_frame
        route.request.is_navigation_request.return_value = True
        handler(route)
        route.fetch.assert_not_called()
        assert route.fulfill.called is (url == target)
        assert route.abort.called is (url != target)


def test_unsettled_request_stops_before_navigation(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = Guard()
    page, cta = MagicMock(), MagicMock()
    monkeypatch.setattr(browser, "drain_reads", lambda *_: False)
    assert not browser.follow_summary(page, guard, SOURCE, cta)
    assert not browser.separate_sample(page, guard)
    cta.click.assert_not_called()
    page.goto.assert_not_called()


@pytest.mark.parametrize(
    "case", ["playlist", "clip", "invalid", "switched", "timeout", "expired", "forbidden", "logout"]
)
def test_early_player_waits_only_for_current_verified_detail(
    case: str,
    api: dict[str, Any],
    idle: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = media_guard(api, LIVE)
    guard.media.verified = False
    page = guard.media.page
    assert isinstance(page, MagicMock)
    route = player(guard, LIVE, PLAYLIST if case == "playlist" else CLIP)
    path = API + "live-sessions/" + LIVE
    now = [1.0]
    monkeypatch.setattr(browser, "monotonic", lambda: now[0])

    def wait(event: str, predicate: Any, *, timeout: int) -> MagicMock:
        assert event == "response"
        assert timeout == 8000
        route.fetch.assert_not_called()
        idle.assert_not_called()
        assert guard.active_reads == 1
        if case == "timeout":
            raise BrowserTimeout("private")
        reply = MagicMock(url=ORIGIN + path, status=403 if case == "forbidden" else 200)
        reply.request.method = "GET"
        reply.request.frame = page.main_frame
        assert not predicate(MagicMock(url=ORIGIN + path + "/playback"))
        assert not predicate(MagicMock(url=ORIGIN + API + "live-sessions/" + SOURCE))
        assert predicate(reply)
        if case == "switched":
            guard.media.select("sample", api[path])
            guard.observe(path + "/playback", "", api[path + "/playback"])
        if case == "logout":
            guard.logged = False
        detail = fake(ORIGIN + path)
        detail.fetch.return_value.status = reply.status
        detail.fetch.return_value.json.return_value = api[path] | (
            {"content_id": SOURCE} if case == "invalid" else {}
        )
        guard.route(detail)
        now[0] += 8 if case == "expired" else 2
        return reply

    page.wait_for_event.side_effect = wait
    guard.route(route)
    page.wait_for_event.assert_called_once()
    assert guard.active_reads == 0
    if case in {"playlist", "clip"}:
        idle.assert_called_once()
        route.fetch.assert_called_once_with(max_redirects=0, timeout=6000)
        route.fulfill.assert_called_once()
        assert not guard.errors
    else:
        route.fetch.assert_not_called()
        route.abort.assert_called_once()
        assert set(guard.errors) - {"reads_blocked"}


@pytest.mark.parametrize(
    "case",
    [
        "overlap",
        "after_abort",
        "historical",
        "http",
        "reset",
        "missing_reason",
        "first_http",
        "other_url",
        "other_query",
        "old_response",
        "foreign_frame",
        "redirect",
        "navigation",
        "other_page",
        "rebound",
        "unverified",
        "different_content",
        "not_closed",
        "late",
        "duplicate",
        "logged_out",
        "expired",
        "failed_second",
        "cancelled_twice",
        "stale_page",
        "wrong_response",
    ],
)
def test_cancelled_read_requires_new_same_bound_detail(
    api: dict[str, Any],
    case: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sid = SOURCE if case == "historical" else LIVE
    guard = media_guard(api, sid)
    page = guard.media.page
    assert isinstance(page, MagicMock)
    page.url = page.main_frame.url
    path = API + "live-sessions/" + sid
    url = ORIGIN + path + "?q=private"
    first, second = fake(url).request, fake(url).request
    for req in (first, second):
        req.frame = page.main_frame
        req.redirected_from = None
        req.is_navigation_request.return_value = False
    first.failure = "net::ERR_ABORTED"
    first.response.return_value = None
    second.failure = None
    reply = second.response.return_value
    reply.url, reply.status, reply.request = url, 200, second
    reply.json.return_value = dict(api[path])
    page.expect_request.return_value.__enter__.return_value.value = first
    now = [1.0]
    monkeypatch.setattr(browser, "monotonic", lambda: now[0])
    events: dict[str, Any] = {}
    page.on.side_effect = events.__setitem__

    def send() -> None:
        if case != "old_response":
            events["request"](second)
        events["requestfinished"](second)

    def tick(_: int) -> None:
        if case == "after_abort":
            send()
        now[0] += 1

    page.wait_for_timeout.side_effect = tick

    def click() -> None:
        events["request"](first)
        match case:
            case "http":
                reply.status = 503
            case "reset":
                first.failure = "net::ERR_CONNECTION_RESET"
            case "missing_reason":
                first.failure = None
            case "first_http":
                first.response.return_value = MagicMock(status=503)
            case "other_url":
                second.url = ORIGIN + API + "live-sessions/" + SOURCE
            case "other_query":
                second.url = url + "&cursor=other"
            case "foreign_frame":
                second.frame = MagicMock()
            case "redirect":
                second.redirected_from = first
            case "navigation":
                second.is_navigation_request.return_value = True
            case "other_page":
                page.url = ORIGIN + "/live/" + SOURCE
            case "rebound":
                guard.media.identity = tuple(list(guard.media.identity or ()))
            case "unverified":
                guard.media.verified = False
            case "different_content":
                reply.json.return_value["content_id"] = OLD
            case "not_closed":
                reply.json.return_value["session_state"] = "ACTIVE"
            case "late":
                now[0] += 8.1
            case "duplicate":
                events["request"](second)
            case "logged_out":
                guard.logged = False
            case "expired":
                guard.session = False
            case "failed_second":
                second.failure = "net::ERR_FAILED"
            case "cancelled_twice":
                second.failure = "net::ERR_ABORTED"
            case "wrong_response":
                reply.request = first
        if case != "after_abort":
            send()
        if case == "stale_page":
            page.url += "?other=1"

    action = MagicMock(side_effect=click)
    ok = read_after(page, "sample_detail", path, action, detail_guard=guard)
    assert ok is (case in {"overlap", "after_abort", "historical"})
    action.assert_called_once()
    assert page.remove_listener.call_count == 2
    assert page.wait_for_timeout.call_count <= 8
    out = capsys.readouterr().out
    assert ("sample_detail_replacement_verified=True" in out) is ok
    assert "private" not in out
    assert sid not in out
