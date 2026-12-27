"""独立验证合成服务的边界，不启动浏览器或访问任何 API。"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_notification_batches_browser import BATCH, NOTICES, Notices, notice
from test_notifications_browser import ORIGIN

HEADERS = {"idempotency-key": "fixture-one", "x-csrf-token": "fixture-only"}
KEY = {"idempotency-key": "fixture-one"}


@pytest.fixture
def store() -> Notices:
    data = Notices("fixture-only")
    page = data.listing("filter=active&limit=10")
    assert page["total"] == 12
    assert len(page["items"]) == 10
    assert page["next_cursor"] == "active-next"
    return data


def test_scope_snapshot_does_not_expand_on_replay(store: Notices) -> None:
    request = {"mode": "all", "filter": "active"}
    receipt = store.command("POST", BATCH + "/prepare", HEADERS, request)
    path = BATCH + "/" + receipt["batch_id"] + "/apply"
    assert receipt["total"] == 11
    assert receipt["status"] == "prepared"
    assert store.health()["unread"] == 15
    store.fault = "concurrent"
    result = store.command("POST", path, HEADERS, None)
    assert result["updated"] == 10
    assert result["already_read"] == 0
    assert result["skipped_ids"] == [notice(1)["id"]]
    assert result["status"] == "applied"
    assert store.health()["unread"] == 6
    assert store.health()["active"] == 13
    assert store.health()["critical"] == 1
    assert all(not r["read_at"] for r in store.filtered("resolved"))
    assert store.command("POST", BATCH + "/prepare", HEADERS, request) == result
    assert store.command("POST", path, HEADERS, None) == result
    assert store.command("GET", BATCH + "/receipt", KEY, None) == result
    assert store.health()["unread"] == 6
    assert len(store.rows) == 17


@pytest.mark.parametrize(
    "fault",
    [
        "empty",
        "already",
        "other_page",
        "other_filter",
        "stale",
        "duplicate",
        "csrf",
        "wrong_scope",
        "extra",
        "missing_key",
    ],
)
def test_request_must_match_current_selection(store: Notices, fault: str) -> None:
    number = {"other_page": 11, "already": 2, "other_filter": 13}.get(fault, 1)
    row = notice(number)
    item = {"id": row["id"], "revision": row["revision"]}
    request = {"mode": "selected", "filter": "active", "items": [item]}
    headers = HEADERS.copy()
    match fault:
        case "empty":
            request["items"] = []
        case "duplicate":
            request["items"] = [item, item]
        case "csrf":
            headers.pop("x-csrf-token")
        case "missing_key":
            headers.pop("idempotency-key")
        case "wrong_scope":
            request["filter"] = "all"
        case "extra":
            request["mode"] = "all"
        case "stale":
            item["revision"] = 9
    with pytest.raises((AssertionError, KeyError)):
        store.command("POST", BATCH + "/prepare", headers, request)
    assert not store.batches
    assert store.health()["unread"] == 15


@pytest.mark.parametrize(
    "fault", ["cross_key", "cross_scope", "wrong_id", "receipt_csrf", "apply_body", "no_csrf"]
)
def test_receipts_and_application_are_bound(store: Notices, fault: str) -> None:
    receipt = store.command(
        "POST", BATCH + "/prepare", HEADERS, {"mode": "all", "filter": "active"}
    )
    path = BATCH + "/" + receipt["batch_id"] + "/apply"

    def attempt() -> None:
        match fault:
            case "cross_key":
                store.command("GET", BATCH + "/receipt", {"idempotency-key": "other"}, None)
            case "cross_scope":
                store.command("POST", BATCH + "/prepare", HEADERS, {"mode": "all", "filter": "all"})
            case "wrong_id":
                store.command("POST", BATCH + "/other/apply", HEADERS, None)
            case "receipt_csrf":
                store.command("GET", BATCH + "/receipt", HEADERS, None)
            case "apply_body":
                store.command("POST", path, HEADERS, {"override": "all"})
            case "no_csrf":
                store.command("POST", path, KEY, None)

    with pytest.raises((AssertionError, KeyError)):
        attempt()
    assert receipt["status"] == "prepared"
    assert store.health()["unread"] == 15


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("GET", "http://127.0.0.1:8080" + NOTICES),
        ("GET", "https://example.invalid/"),
        ("GET", ORIGIN + "/api/v1/session/login"),
        ("POST", ORIGIN + "/api/v1/session/logout"),
        ("POST", ORIGIN + NOTICES + "/1/read"),
        ("PATCH", ORIGIN + NOTICES),
        ("GET", ORIGIN + NOTICES + "?filter=active&limit=10&cursor=resolved-next"),
        ("POST", ORIGIN + BATCH + "/prepare?all=1"),
    ],
)
def test_synthetic_routes_never_use_network(store: Notices, method: str, url: str) -> None:
    route = MagicMock()
    route.request.url = url
    route.request.method = method
    with pytest.raises((KeyError, AssertionError)):
        store.serve(route, Path("."), {})
    route.fetch.assert_not_called()
    route.continue_.assert_not_called()
    route.fulfill.assert_not_called()


@pytest.mark.parametrize(("fault", "status"), [("expired", 409), ("forbidden", 403)])
def test_rejected_apply_never_touches_rows(store: Notices, fault: str, status: int) -> None:
    receipt = store.command(
        "POST", BATCH + "/prepare", HEADERS, {"mode": "all", "filter": "active"}
    )
    store.fault = fault
    route = MagicMock()
    req = route.request
    req.url = ORIGIN + BATCH + "/" + receipt["batch_id"] + "/apply"
    req.headers = HEADERS
    req.method = "POST"
    req.post_data = None
    store.serve(route, Path("."), {})
    assert route.fulfill.call_args.kwargs["status"] == status
    assert store.health()["unread"] == 15
    assert receipt["status"] == "prepared"
    assert store.calls == ["prepare", "apply"]
    assert len(set(store.keys)) == 1


@pytest.mark.parametrize(("fault", "status"), [("denied", 403), ("revoked", 401)])
def test_list_and_session_loss_are_distinct(store: Notices, fault: str, status: int) -> None:
    store.fault = fault
    route = MagicMock()
    route.request.url = ORIGIN + NOTICES + "?filter=active&limit=10"
    route.request.method = "GET"
    fixtures = {"sessionFixture": {"authenticated": True, "password_required": False}}
    store.serve(route, Path("."), fixtures)
    assert route.fulfill.call_args.kwargs["status"] == status
    assert "items" not in route.fulfill.call_args.kwargs["json"]
    route.request.url = ORIGIN + "/api/v1/session"
    store.serve(route, Path("."), fixtures)
    assert route.fulfill.call_args.kwargs["json"]["authenticated"] is (status == 403)
    store.fault = ""
    store.csrf = "session-two"
    store.serve(route, Path("."), fixtures)
    assert route.fulfill.call_args.kwargs["json"]["authenticated"] is True
    with pytest.raises(AssertionError):
        store.command("POST", BATCH + "/prepare", HEADERS, {"mode": "all", "filter": "active"})
    assert not store.calls
    route.fetch.assert_not_called()
