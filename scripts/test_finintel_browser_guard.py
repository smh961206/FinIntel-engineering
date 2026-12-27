"""仅注入合成路由，禁止本机连接、启动浏览器或读取真实会话。"""

from datetime import date
from unittest.mock import MagicMock
from urllib.parse import urlencode

import pytest
from test_finintel_login_browser import API, LOGIN, ORIGIN, Guard, day_bounds, report_check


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


def test_today_requires_matching_session_and_delivered_version() -> None:
    guard = Guard()
    guard.day = date(2026, 12, 27)
    session = "12345678-1111-4222-8333-012345678901"
    row = {
        "id": session,
        "content_id": "12345678-1111-4222-8333-012345678902",
        "creator_name": "申明辉",
        "session_state": "CLOSED",
        "platform": "bilibili",
        "detected_at": "2026-12-26T16:00:00Z",
        "ended_at": "2026-12-27T00:05:00Z",
    }
    path = API + "live-sessions"
    query = urlencode({"from": "2026-12-26T16:00:00Z", "to": "2026-12-27T16:00:00Z"})
    guard.observe(path, query, {"items": [row | {"detected_at": "2026-12-26T15:59:59Z"}]})
    assert guard.scoped
    assert not bool(guard.in_range)
    assert not bool(guard.target)
    for patch in (
        {"platform": "douyin"},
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


def test_scope_and_filtered_items() -> None:
    guard = Guard()
    guard.target = "synthetic"
    path = API + "tasks"
    guard.observe(path, "live_session_id=synthetic&focus=partial", {"items": []})
    assert guard.legacy_queries == 1
    guard.observe(path, "states=SUCCESS", {"items": [{"state": "FAILED"}]})
    assert not bool(guard.completed_rows_valid)
    guard.observe(path, "states=SUCCESS", {"items": [{"state": "SUCCESS"}]})
    assert guard.completed_rows_valid
