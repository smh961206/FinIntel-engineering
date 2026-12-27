"""仅注入合成路由，禁止本机连接、启动浏览器或读取真实会话。"""

from datetime import date
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlencode

import pytest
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
