"""独立验证合成服务的边界，不启动浏览器或访问任何 API。"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_notification_batches_browser import BATCH, NOTICES, Notices, new_evidence_dir, notice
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
    store.during_confirmation(HEADERS["idempotency-key"])
    assert store.health()["unread"] == 16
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


def test_cancel_then_prepare_again_never_applies_old_snapshot(store: Notices) -> None:
    request = {"mode": "all", "filter": "active"}
    original = store.command("POST", BATCH + "/prepare", HEADERS, request)
    assert store.health()["unread"] == 15
    other = {**HEADERS, "idempotency-key": "second"}
    current = store.command("POST", BATCH + "/prepare", other, request)
    assert original["batch_id"] != current["batch_id"]
    store.during_confirmation("second")
    assert store.health()["unread"] == 16
    outcome = store.command("POST", BATCH + "/" + current["batch_id"] + "/apply", other, None)
    assert outcome["updated"] == 10
    assert outcome["skipped_ids"] == [notice(1)["id"]]
    assert store.rows[0]["read_at"] is None
    assert store.rows[1]["read_at"] is None
    assert store.rows[3]["read_at"] is not None
    assert original["status"] == "prepared"
    assert store.calls == ["prepare", "prepare", "apply"]
    assert store.keys == ["fixture-one", "second", "second"]


def test_expired_snapshot_must_not_reach_apply(store: Notices) -> None:
    store.fault = "short_lived"
    receipt = store.command(
        "POST", BATCH + "/prepare", HEADERS, {"mode": "all", "filter": "active"}
    )
    receipt["expires_at"] = "2000-01-01T00:00:00Z"
    with pytest.raises(AssertionError):
        store.command("POST", BATCH + "/" + receipt["batch_id"] + "/apply", HEADERS, None)
    assert store.health()["unread"] == 15
    assert receipt["status"] == "prepared"


def test_conflicting_key_cannot_return_another_snapshot(store: Notices) -> None:
    store.fault = "conflict"
    store.listing("filter=all&limit=10")
    route = MagicMock()
    request = route.request
    request.url = ORIGIN + BATCH + "/prepare"
    request.method = "POST"
    request.headers = HEADERS
    request.post_data = "fixture"
    request.post_data_json = {"mode": "all", "filter": "all"}
    store.serve(route, Path("."), {})
    assert route.fulfill.call_args.kwargs["status"] == 409
    assert store.calls == ["prepare"]
    assert not store.batches
    assert store.health()["unread"] == 15


def test_two_tab_snapshot_keeps_only_new_and_renewed_unread(store: Notices) -> None:
    store.rows = [notice(1), notice(3)]
    assert store.listing("filter=active&limit=10")["total"] == 2
    receipt = store.command(
        "POST", BATCH + "/prepare", HEADERS, {"mode": "all", "filter": "active"}
    )
    store.during_confirmation(HEADERS["idempotency-key"])
    assert store.health()["unread"] == 3
    assert receipt["total"] == 2
    assert store.calls == ["prepare"]
    assert receipt["status"] == "prepared"
    with pytest.raises((AssertionError, KeyError)):
        store.during_confirmation(HEADERS["idempotency-key"])
    result = store.command("POST", BATCH + "/" + receipt["batch_id"] + "/apply", HEADERS, None)
    assert result["updated"] == 1
    assert result["skipped_ids"] == [notice(1)["id"]]
    assert store.health()["unread"] == 2
    assert store.health()["active"] == 3
    assert [(r["id"], r["revision"]) for r in store.filtered("unread")] == [
        (notice(0)["id"], 1),
        (notice(1)["id"], 99),
    ]
    assert store.calls == ["prepare", "apply"]
    assert len(set(store.keys)) == 1
    with pytest.raises(AssertionError):
        store.during_confirmation(HEADERS["idempotency-key"])


def test_synthetic_evidence_must_use_fresh_separate_directory(tmp_path: Path) -> None:
    bundle = tmp_path / "dist"
    bundle.mkdir()
    target = tmp_path / "evidence"
    assert new_evidence_dir(bundle, target) == target.resolve()
    assert target.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        new_evidence_dir(bundle, target)
    with pytest.raises(ValueError, match="证据目录"):
        new_evidence_dir(bundle.resolve(), bundle / "images")
    shortcut = tmp_path / "shortcut"
    shortcut.symlink_to(bundle, target_is_directory=True)
    with pytest.raises(ValueError, match="证据目录"):
        new_evidence_dir(bundle.resolve(), shortcut / "images")
    assert not list(bundle.iterdir())
