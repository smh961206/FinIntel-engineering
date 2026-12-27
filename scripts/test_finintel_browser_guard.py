"""仅注入合成路由，禁止本机连接、启动浏览器或读取真实会话。"""

from datetime import date
from unittest.mock import MagicMock
from urllib.parse import urlencode

import pytest
from check_finintel_delivery_fixture import (
    CHAPTER,
    LIVE,
    MISSING,
    MIXED,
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
    pending_scope,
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


def test_empty_today_and_previous_day_require_matching_session_and_delivered_version() -> None:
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
    detail = row | {"analysis_progress": {"summary_state": "READY", "task_id": "published"}}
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
    summary = {
        "task_id": "published",
        "content_id": row["content_id"],
        "session_id": session,
        "version": "v1",
        "sections": [{"text": "合成摘要"}],
    }
    for change in (
        {"task_id": "prior"},
        {"content_id": "different"},
        {"version": ""},
        {"sections": None},
        {"sections": [{"text": "  "}], "brief": {"text": " "}},
        {"version": " "},
        {"session_id": "different"},
    ):
        guard.observe(guard.summary_path, "", summary | change)
        assert not bool(guard.summary_readable)
    guard.observe(guard.summary_path, "", summary)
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
    guard.observe(guard.summary_path, "", summary)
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


def test_synthetic_task_projection_and_search() -> None:
    templates = (
        "taskFixture",
        "sessionFixture",
        "healthFixture",
        "snapshotFixture",
        "credentialPageFixture",
    )
    api = samples(Guard(), {key: {} for key in templates})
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
    assert not summary_task(page, False)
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
