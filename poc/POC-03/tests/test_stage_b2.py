from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest
from finintel_poc03 import stage_b2
from finintel_poc03.douyin_web import (
    DouyinLiveRoomIdentity,
    DouyinStreamCandidate,
    DouyinUserLiveStatus,
    DouyinWebStreamData,
)
from finintel_poc03.models import ErrorCode, Platform, PlatformError
from finintel_poc03.platform_session import SessionResult, SessionSource, SessionStateStatus
from playwright.sync_api import BrowserContext
from pydantic import SecretStr


@dataclass
class _Response:
    status: int
    headers: dict[str, str]
    payload: dict[str, Any] | None = None
    disposed: bool = False

    def body(self) -> bytes:
        import json

        return json.dumps(self.payload or {}).encode()

    def dispose(self) -> None:
        self.disposed = True


class _Request:
    def __init__(self, responses: list[_Response]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str],
        max_redirects: int,
        max_retries: int,
        timeout: int,
    ) -> _Response:
        assert (max_redirects, max_retries, timeout) == (0, 0, 30_000)
        self.calls.append((url, dict(headers)))
        return self.responses.pop(0)


class _Context:
    def __init__(self, responses: list[_Response]) -> None:
        self.request = _Request(responses)


class _AuthPage:
    def __init__(self, title: str) -> None:
        self._title = title

    def title(self) -> str:
        return self._title


class _AuthContext:
    def __init__(self, cookie_names: set[str]) -> None:
        self.cookie_names = cookie_names

    def cookies(self, _urls: list[str]) -> list[dict[str, str]]:
        return [
            {"name": name, "value": "fixture-secret", "domain": ".douyin.com"}
            for name in self.cookie_names
        ]


def test_get_json_follows_validated_redirect_and_strips_cross_origin_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redirect_response = _Response(
        status=302,
        headers={"location": "https://api.example.com/next"},
    )
    success_response = _Response(status=200, headers={}, payload={"ok": True})
    context = _Context([redirect_response, success_response])
    validated: list[str] = []
    monkeypatch.setattr(stage_b2, "_validated_api_url", validated.append)

    payload, redirects = stage_b2._get_json(
        cast(BrowserContext, context),
        "https://live.example.com/start",
        headers={
            "Referer": "https://live.example.com/room",
            "Authorization": "secret",
            "Cookie": "session=secret",
        },
    )

    assert payload == {"ok": True}
    assert redirects == 1
    assert validated == [
        "https://live.example.com/start",
        "https://api.example.com/next",
    ]
    assert context.request.calls[1][1] == {"Referer": "https://live.example.com/room"}
    assert redirect_response.disposed is True
    assert success_response.disposed is True


def test_get_json_stops_after_redirect_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    context = _Context(
        [
            _Response(
                status=302,
                headers={"location": f"https://api.example.com/{index + 1}"},
            )
            for index in range(stage_b2.MAX_API_REDIRECTS + 1)
        ]
    )
    monkeypatch.setattr(stage_b2, "_validated_api_url", lambda _url: None)

    with pytest.raises(ValueError, match="redirect limit exceeded"):
        stage_b2._get_json(
            cast(BrowserContext, context),
            "https://api.example.com/0",
            headers={},
        )


def test_probe_douyin_live_queries_uid_status_then_room_reflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status_response = _Response(
        status=200,
        headers={},
        payload={
            "status_code": 0,
            "data": [
                {
                    "user_live": [
                        {
                            "user_id": 123456789,
                            "live_status": 1,
                            "room_id": 987654321,
                            "room_id_str": "987654321",
                        }
                    ]
                }
            ],
        },
    )
    reflow_response = _Response(
        status=200,
        headers={},
        payload={
            "status_code": 0,
            "data": {
                "room": {
                    "id": 987654321,
                    "id_str": "987654321",
                    "status": 2,
                    "owner": {
                        "sec_uid": "sec-fixture",
                        "web_rid": "352031498645",
                    },
                }
            },
        },
    )

    class ProbeContext(_Context):
        def close(self) -> None:
            return None

    class ProbeBrowser:
        def close(self) -> None:
            return None

    context = ProbeContext([status_response, reflow_response])
    monkeypatch.setattr(stage_b2, "_validated_api_url", lambda _url: None)
    monkeypatch.setattr(stage_b2, "_storage_state", lambda _run: None)
    monkeypatch.setattr(stage_b2, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(stage_b2, "_launch_browser", lambda _playwright: ProbeBrowser())
    monkeypatch.setattr(
        stage_b2,
        "_new_context",
        lambda _browser, storage_state=None: context,
    )
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=Path("/tmp"),
        media_dir=Path("/tmp"),
        approval_reference="offline-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={},
    )

    probe = stage_b2._probe_douyin_live(run, profile)

    assert probe.status.status == 1
    assert probe.status.provider_room_id == "987654321"
    assert probe.room is not None
    assert probe.room.web_rid == "352031498645"
    assert probe.evidence["status_response_shape"]["classification"] == "EXPECTED_USER_PRESENT"
    assert probe.evidence["status_response_shape"]["matched_live_status"] == 1
    assert probe.evidence["reflow_response_shape"]["classification"] == "ROOM_PRESENT"
    assert probe.evidence["reflow_response_shape"]["room_id_matches"] is True
    assert probe.evidence["reflow_response_shape"]["owner_sec_uid_matches"] is True
    assert probe.evidence["reflow_response_shape"]["web_rid_present"] is True
    first_url = context.request.calls[0][0]
    second_url = context.request.calls[1][0]
    assert urlsplit(first_url).path == "/webcast/distribution/check_user_live_status/"
    assert parse_qs(urlsplit(first_url).query)["user_ids"] == ["123456789"]
    assert urlsplit(second_url).path == "/webcast/room/reflow/info/"
    assert parse_qs(urlsplit(second_url).query)["room_id"] == ["987654321"]


def test_probe_douyin_live_compares_login_and_anonymous_cookie_contexts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status_live = _Response(
        status=200,
        headers={},
        payload={
            "status_code": 0,
            "data": [
                {
                    "user_live": [
                        {
                            "user_id": 123456789,
                            "live_status": 1,
                            "room_id": 987654321,
                        }
                    ]
                }
            ],
        },
    )
    status_anonymous = _Response(
        status=200,
        headers={},
        payload={"status_code": 0, "data": [{"user_live": []}]},
    )
    reflow_payload = {
        "status_code": 0,
        "data": {
            "room": {
                "id": 987654321,
                "status": 2,
                "owner": {
                    "sec_uid": "sec-fixture",
                    "web_rid": "352031498645",
                },
            }
        },
    }
    reflow_authenticated = _Response(status=200, headers={}, payload=reflow_payload)
    reflow_anonymous = _Response(status=200, headers={}, payload=reflow_payload)

    class ProbeContext(_Context):
        def close(self) -> None:
            return None

    class ProbeBrowser:
        def close(self) -> None:
            return None

    contexts = [
        ProbeContext([status_live, reflow_authenticated]),
        ProbeContext([status_anonymous]),
        ProbeContext([reflow_anonymous]),
    ]
    storage_states: list[Any] = []

    def fresh_context(_browser: object, storage_state: Any = None) -> ProbeContext:
        storage_states.append(storage_state)
        return contexts.pop(0)

    monkeypatch.setattr(stage_b2, "_validated_api_url", lambda _url: None)
    monkeypatch.setattr(
        stage_b2,
        "_storage_state",
        lambda _run: {"cookies": [{"name": "sessionid"}], "origins": []},
    )
    monkeypatch.setattr(stage_b2, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(stage_b2, "_launch_browser", lambda _playwright: ProbeBrowser())
    monkeypatch.setattr(stage_b2, "_new_context", fresh_context)
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=Path("/tmp"),
        media_dir=Path("/tmp"),
        approval_reference="offline-test",
        douyin_status_cookie_compare=True,
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={},
    )

    probe = stage_b2._probe_douyin_live(run, profile)

    status_comparison = probe.evidence["status_cookie_context_comparison"]
    reflow_comparison = probe.evidence["reflow_cookie_context_comparison"]
    assert status_comparison["status"] == "OBSERVED"
    assert status_comparison["expected_user_presence_matches"] is False
    assert status_comparison["authenticated_context"]["classification"] == "EXPECTED_USER_PRESENT"
    assert status_comparison["without_login_storage_state"]["classification"] == "TARGET_ABSENT"
    assert reflow_comparison["status"] == "OBSERVED"
    assert reflow_comparison["room_id_match_matches"] is True
    assert reflow_comparison["owner_match_matches"] is True
    assert storage_states == [
        {"cookies": [{"name": "sessionid"}], "origins": []},
        None,
        None,
    ]


def test_probe_douyin_live_attaches_redacted_shape_to_empty_data_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status_absent = _Response(
        status=200,
        headers={},
        payload={
            "status_code": 0,
            "data": [],
            "private_debug_value": "must-not-be-recorded",
        },
    )
    status_anonymous = _Response(
        status=200,
        headers={},
        payload={"status_code": 0, "data": []},
    )

    class ProbeContext(_Context):
        def close(self) -> None:
            return None

    class ProbeBrowser:
        def close(self) -> None:
            return None

    contexts = [ProbeContext([status_absent]), ProbeContext([status_anonymous])]
    monkeypatch.setattr(stage_b2, "_validated_api_url", lambda _url: None)
    monkeypatch.setattr(stage_b2, "_storage_state", lambda _run: None)
    monkeypatch.setattr(stage_b2, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(stage_b2, "_launch_browser", lambda _playwright: ProbeBrowser())
    monkeypatch.setattr(
        stage_b2,
        "_new_context",
        lambda _browser, storage_state=None: contexts.pop(0),
    )
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=Path("/tmp"),
        media_dir=Path("/tmp"),
        approval_reference="offline-test",
        douyin_status_cookie_compare=True,
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={},
    )

    with pytest.raises(PlatformError) as absent:
        stage_b2._probe_douyin_live(run, profile)

    assert absent.value.code == ErrorCode.TARGET_ABSENT
    assert absent.value.details is not None
    evidence = absent.value.details["status_query_evidence"]
    assert evidence["response_shape"]["classification"] == "TARGET_ABSENT"
    assert evidence["cookie_context_comparison"]["status"] == "OBSERVED"
    assert "private_debug_value" in evidence["response_shape"]["top_level_keys"]
    assert "must-not-be-recorded" not in repr(absent.value.to_public_dict())


def test_probe_douyin_live_maps_valid_target_absence_to_offline_without_reflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    absent_payload = {"status_code": 0, "data": [{"user_live": []}]}

    class ProbeContext(_Context):
        def close(self) -> None:
            return None

    class ProbeBrowser:
        def close(self) -> None:
            return None

    contexts = [
        ProbeContext([_Response(status=200, headers={}, payload=absent_payload)]),
        ProbeContext([_Response(status=200, headers={}, payload=absent_payload)]),
    ]
    monkeypatch.setattr(stage_b2, "_validated_api_url", lambda _url: None)
    monkeypatch.setattr(stage_b2, "_storage_state", lambda _run: None)
    monkeypatch.setattr(stage_b2, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(stage_b2, "_launch_browser", lambda _playwright: ProbeBrowser())
    monkeypatch.setattr(
        stage_b2,
        "_new_context",
        lambda _browser, storage_state=None: contexts.pop(0),
    )
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=Path("/tmp"),
        media_dir=Path("/tmp"),
        approval_reference="offline-test",
        douyin_status_cookie_compare=True,
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={},
    )

    probe = stage_b2._probe_douyin_live(run, profile)

    assert probe.status.status == 0
    assert probe.status.record_present is False
    assert probe.room is None
    assert probe.evidence["record_present"] is False
    assert probe.evidence["status_response_shape"]["classification"] == "TARGET_ABSENT"
    assert contexts == []


def test_bilibili_auth_preflight_maps_valid_expired_and_permission_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payloads = iter(
        [
            {
                "code": 0,
                "data": {"isLogin": True, "mid": 260295435, "uname": "fixture account"},
            },
            {"code": -101, "data": {}},
            {"code": -403, "data": {}},
            {"code": 0, "data": {"isLogin": False}},
        ]
    )
    monkeypatch.setattr(
        stage_b2,
        "_get_json",
        lambda context, url, headers: (next(payloads), 0),
    )
    context = cast(BrowserContext, object())

    valid = stage_b2._bilibili_auth_preflight(context)
    assert valid["status"] == "VALID"
    assert valid["platform_creator_id"] == "260295435"

    with pytest.raises(PlatformError) as expired:
        stage_b2._bilibili_auth_preflight(context)
    assert expired.value.code == ErrorCode.AUTH_EXPIRED

    with pytest.raises(PlatformError) as denied:
        stage_b2._bilibili_auth_preflight(context)
    assert denied.value.code == ErrorCode.PERMISSION_DENIED

    with pytest.raises(PlatformError) as logged_out:
        stage_b2._bilibili_auth_preflight(context)
    assert logged_out.value.code == ErrorCode.AUTH_EXPIRED


def test_douyin_auth_preflight_requires_valid_session_and_page() -> None:
    page = _AuthPage("李大霄的抖音 - 抖音")
    context = cast(BrowserContext, _AuthContext({"sessionid"}))

    valid = stage_b2._douyin_auth_preflight(
        context,
        cast(Any, page),
        "https://www.douyin.com/user/sec-fixture",
        navigation_status=200,
        authenticated_profile_seen=True,
    )
    assert valid["status"] == "VALID"
    assert valid["platform_creator_id"] == "sec-fixture"

    with pytest.raises(PlatformError) as expired:
        stage_b2._douyin_auth_preflight(
            cast(BrowserContext, _AuthContext(set())),
            cast(Any, page),
            "https://www.douyin.com/user/sec-fixture",
            navigation_status=200,
            authenticated_profile_seen=True,
        )
    assert expired.value.code == ErrorCode.AUTH_EXPIRED

    with pytest.raises(PlatformError) as denied:
        stage_b2._douyin_auth_preflight(
            context,
            cast(Any, page),
            "https://www.douyin.com/user/sec-fixture",
            navigation_status=403,
            authenticated_profile_seen=True,
        )
    assert denied.value.code == ErrorCode.PERMISSION_DENIED

    with pytest.raises(PlatformError) as stale:
        stage_b2._douyin_auth_preflight(
            context,
            cast(Any, page),
            "https://www.douyin.com/user/sec-fixture",
            navigation_status=200,
            authenticated_profile_seen=False,
        )
    assert stale.value.code == ErrorCode.AUTH_EXPIRED


def test_auth_check_writes_rescan_evidence_for_expired_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.BILIBILI,
        target_url="https://space.bilibili.com/8739477",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )

    def expire(**_kwargs: object) -> dict[str, Any]:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "expired",
            retryable=False,
        )

    monkeypatch.setattr(stage_b2, "_auth_preflight", expire)
    path = stage_b2.auth_check(run)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["status"] == "AUTH_EXPIRED"
    assert payload["credential_usable"] is False
    assert payload["requires_rescan"] is True
    assert payload["live_provider_state"] == "UNKNOWN"
    assert "fixture-secret" not in path.read_text(encoding="utf-8")


def test_auto_login_bootstrap_supplies_qr_callback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/target",
        output_dir=tmp_path / "output",
        media_dir=tmp_path / "media",
        approval_reference="offline-test",
        state_dir=tmp_path / "state",
        key_file=tmp_path / "douyin.key",
        credential_id="credential-1",
        auto_login=True,
    )
    observed: dict[str, Any] = {}

    def fake_ensure(
        _login_run: Any,
        *,
        validate: Any,
        authorize_with_qr: Any,
    ) -> SessionResult:
        observed["validate"] = validate
        observed["authorize_with_qr"] = authorize_with_qr
        return SessionResult(
            storage_state={"cookies": []},
            auth={"status": "VALID", "platform": "douyin"},
            source=SessionSource.QR_SCAN,
            initial_state_status=SessionStateStatus.MISSING,
            state_path=tmp_path / "state.state.enc",
        )

    monkeypatch.setattr(stage_b2, "ensure_authorized_session", fake_ensure)

    result = stage_b2._bootstrap_session(run)

    assert result is not None
    assert callable(observed["validate"])
    assert callable(observed["authorize_with_qr"])
    assert stage_b2._session_evidence(result)["auth_source"] == "QR_SCAN"


def test_douyin_profile_extracts_web_rid_from_first_party_payload() -> None:
    web_rid = stage_b2._douyin_profile_web_rid(
        {
            "user": {
                "sec_uid": "sec-fixture",
                "room_data": {
                    "roomId": "provider-room-must-not-be-used",
                    "webRid": "352031498645",
                },
            }
        }
    )

    assert web_rid == "352031498645"
    assert (
        stage_b2._douyin_profile_web_rid(
            {"user": {"sec_uid": "sec-fixture", "room_data": {"room_id": "provider-room"}}}
        )
        is None
    )
    assert (
        stage_b2._douyin_profile_web_rid(
            {
                "user": {
                    "sec_uid": "sec-fixture",
                    "room_data": json.dumps({"web_rid": "352031498646"}),
                }
            }
        )
        == "352031498646"
    )


def test_douyin_profile_extracts_numeric_uid_without_requiring_web_rid() -> None:
    assert (
        stage_b2._douyin_profile_uid(
            {
                "user": {
                    "uid": 123456789,
                    "sec_uid": "sec-fixture",
                }
            }
        )
        == "123456789"
    )
    assert stage_b2._douyin_profile_uid({"user": {"sec_uid": "sec-fixture"}}) is None


def test_stage_b2_cli_rejects_manual_live_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "stage_b2",
            "--mode",
            "bind",
            "--platform",
            "douyin",
            "--target-url",
            "https://www.douyin.com/user/sec-fixture",
            "--output-dir",
            str(tmp_path),
            "--media-dir",
            str(tmp_path),
            "--approval-reference",
            "offline-test",
            "--live-url",
            "https://live.douyin.com/352031498645",
        ],
    )

    with pytest.raises(SystemExit) as context:
        stage_b2.parse_args()

    assert context.value.code == 2


def test_bilibili_room_data_uses_profile_resolved_standard_room(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.BILIBILI,
        target_url="https://space.bilibili.com/8739477",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    monkeypatch.setattr(
        stage_b2,
        "_bilibili_room_id",
        lambda item: (
            545068,
            {
                "expected_uid": "8739477",
                "live_room_url": "https://live.bilibili.com/545068",
            },
        ),
    )
    monkeypatch.setattr(stage_b2, "_storage_state", lambda item: None)
    monkeypatch.setattr(stage_b2, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(stage_b2, "_launch_browser", lambda playwright: _Closable())
    monkeypatch.setattr(stage_b2, "_new_context", lambda browser, storage_state=None: _Closable())
    monkeypatch.setattr(
        stage_b2,
        "_get_json",
        lambda context, url, headers: (
            {
                "code": 0,
                "data": {
                    "room_id": 545068,
                    "uid": 8739477,
                    "live_status": 0,
                },
            },
            0,
        ),
    )

    data, evidence, live_url = stage_b2._bilibili_room_data(run)

    assert data["room_id"] == 545068
    assert evidence["room"]["binding_mode"] == "AUTO"
    assert evidence["room"]["room_id_source"] == "BILIBILI_PROFILE_API"
    assert "short_id" not in evidence["room"]
    assert "room_id_aliases" not in evidence["room"]
    assert evidence["target_uid_recheck"]["matches"] is True
    assert live_url == "https://live.bilibili.com/545068"


def test_bilibili_room_data_rejects_wrong_uid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.BILIBILI,
        target_url="https://space.bilibili.com/8739477",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    monkeypatch.setattr(
        stage_b2,
        "_bilibili_room_id",
        lambda item: (
            545068,
            {
                "expected_uid": "8739477",
            },
        ),
    )
    monkeypatch.setattr(stage_b2, "_storage_state", lambda item: None)
    monkeypatch.setattr(stage_b2, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(stage_b2, "_launch_browser", lambda playwright: _Closable())
    monkeypatch.setattr(stage_b2, "_new_context", lambda browser, storage_state=None: _Closable())
    monkeypatch.setattr(
        stage_b2,
        "_get_json",
        lambda context, url, headers: (
            {
                "code": 0,
                "data": {
                    "room_id": 545068,
                    "uid": 1,
                    "live_status": 1,
                },
            },
            0,
        ),
    )

    with pytest.raises(PlatformError) as context:
        stage_b2._bilibili_room_data(run)

    assert context.value.code == ErrorCode.TARGET_MISMATCH


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("live_status", 0, ErrorCode.NOT_LIVE),
        ("is_hidden", True, ErrorCode.PERMISSION_DENIED),
        ("is_locked", True, ErrorCode.PERMISSION_DENIED),
        ("encrypted", True, ErrorCode.PERMISSION_DENIED),
    ],
)
def test_bilibili_recordability_guard_rejects_non_live_or_protected_rooms(
    field: str,
    value: object,
    expected: ErrorCode,
) -> None:
    data: dict[str, Any] = {
        "live_status": 1,
        "is_hidden": False,
        "is_locked": False,
        "encrypted": False,
        "pwd_verified": False,
    }
    data[field] = value

    with pytest.raises(PlatformError) as context:
        stage_b2._require_bilibili_recordable(data)

    assert context.value.code == expected


def test_bilibili_verified_password_can_pass_encrypted_room_guard() -> None:
    stage_b2._require_bilibili_recordable(
        {
            "live_status": 1,
            "is_hidden": False,
            "is_locked": False,
            "encrypted": True,
            "pwd_verified": True,
        }
    )


def test_bilibili_media_candidates_fall_back_to_hls() -> None:
    playurl = {
        "stream": [
            {
                "protocol_name": "http_stream",
                "format": [
                    {
                        "format_name": "flv",
                        "codec": [
                            {
                                "codec_name": "hevc",
                                "current_qn": 250,
                                "drm": False,
                                "base_url": "/hevc.flv",
                                "url_info": [{"host": "https://cdn.example", "extra": ""}],
                            }
                        ],
                    }
                ],
            },
            {
                "protocol_name": "http_hls",
                "format": [
                    {
                        "format_name": "ts",
                        "codec": [
                            {
                                "codec_name": "avc",
                                "current_qn": 250,
                                "drm": False,
                                "base_url": "/avc.m3u8",
                                "url_info": [{"host": "https://hls.example", "extra": ""}],
                            }
                        ],
                    }
                ],
            },
        ]
    }

    candidates, _summaries, _hosts = stage_b2._bilibili_media_candidates(playurl)

    assert len(candidates) == 1
    assert candidates[0].protocol == "HLS_TS"
    assert candidates[0].source_url == "https://hls.example/avc.m3u8"


def test_bilibili_media_candidates_prefer_non_drm_avc() -> None:
    playurl = {
        "stream": [
            {
                "protocol_name": "http_stream",
                "format": [
                    {
                        "format_name": "flv",
                        "codec": [
                            {
                                "codec_name": "avc",
                                "current_qn": 250,
                                "drm": False,
                                "base_url": "/avc.flv?",
                                "url_info": [
                                    {
                                        "host": "https://cdn.example",
                                        "extra": "token=fixture",
                                    }
                                ],
                            },
                            {
                                "codec_name": "hevc",
                                "current_qn": 250,
                                "drm": False,
                                "base_url": "/hevc.flv?",
                                "url_info": [{"host": "https://cdn.example", "extra": ""}],
                            },
                        ],
                    }
                ],
            },
            {
                "protocol_name": "http_hls",
                "format": [
                    {
                        "format_name": "ts",
                        "codec": [
                            {
                                "codec_name": "avc",
                                "current_qn": 250,
                                "drm": False,
                                "base_url": "/avc.m3u8?",
                                "url_info": [{"host": "https://hls.example", "extra": ""}],
                            }
                        ],
                    }
                ],
            },
        ]
    }

    candidates, summaries, hosts = stage_b2._bilibili_media_candidates(playurl)

    assert candidates[0].protocol == "FLV"
    assert candidates[0].source_url == "https://cdn.example/avc.flv?token=fixture"
    assert any(item["protocol"] == "http_hls" for item in summaries)
    assert hosts == {"cdn.example", "hls.example"}


def test_bilibili_media_preference_selects_requested_family_and_fallbacks() -> None:
    candidates = [
        stage_b2.BilibiliMediaCandidate(
            priority=0,
            qn=250,
            protocol="FLV",
            codec="H.264",
            source_url="https://flv-1.example/live.flv",
            host="flv-1.example",
        ),
        stage_b2.BilibiliMediaCandidate(
            priority=0,
            qn=250,
            protocol="FLV",
            codec="H.264",
            source_url="https://flv-2.example/live.flv",
            host="flv-2.example",
        ),
        stage_b2.BilibiliMediaCandidate(
            priority=1,
            qn=250,
            protocol="HLS_TS",
            codec="H.264",
            source_url="https://hls-1.example/live.m3u8",
            host="hls-1.example",
        ),
        stage_b2.BilibiliMediaCandidate(
            priority=2,
            qn=250,
            protocol="HLS_FMP4",
            codec="H.264",
            source_url="https://hls-2.example/live.m3u8",
            host="hls-2.example",
        ),
    ]

    flv, flv_fallbacks = stage_b2._select_bilibili_media_candidate(candidates, "flv")
    hls, hls_fallbacks = stage_b2._select_bilibili_media_candidate(candidates, "hls")

    assert flv.protocol == "FLV"
    assert flv_fallbacks == ("https://flv-2.example/live.flv",)
    assert hls.protocol == "HLS_TS"
    assert hls_fallbacks == ("https://hls-2.example/live.m3u8",)


def test_bilibili_media_preference_fails_explicitly_when_family_is_absent() -> None:
    candidates = [
        stage_b2.BilibiliMediaCandidate(
            priority=0,
            qn=250,
            protocol="FLV",
            codec="H.264",
            source_url="https://flv-1.example/live.flv",
            host="flv-1.example",
        )
    ]

    with pytest.raises(PlatformError) as context:
        stage_b2._select_bilibili_media_candidate(candidates, "hls")

    assert context.value.code == ErrorCode.UNSUPPORTED_LIVE_FORMAT


def test_douyin_cookie_header_is_read_from_storage_state_without_browser(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    monkeypatch.setattr(
        stage_b2,
        "_storage_state",
        lambda _run: {
            "cookies": [
                {"name": "ttwid", "value": "visitor-id", "domain": ".douyin.com"},
                {"name": "msToken", "value": "token-fixture", "domain": "live.douyin.com"},
                {"name": "unrelated", "value": "secret", "domain": "example.com"},
            ],
            "origins": [],
        },
    )

    def fail_browser() -> None:
        raise AssertionError("stream preparation must not launch Chromium")

    monkeypatch.setattr(stage_b2, "sync_playwright", fail_browser)

    assert stage_b2._douyin_cookie_header(run) == ("ttwid=visitor-id; msToken=token-fixture")


def test_resolve_douyin_uses_web_enter_data_and_private_cookie(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    candidate = DouyinStreamCandidate(
        quality="ORIGIN",
        protocol="FLV",
        access_reference=SecretStr("https://media.example/live.flv?token=fixture"),
    )
    data = DouyinWebStreamData(
        web_rid="352031498645",
        provider_room_id="provider-room",
        status=2,
        anchor_name="fixture anchor",
        anchor_sec_uid="sec-fixture",
        flv_candidates=(candidate,),
        observed_at=datetime.now(UTC),
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={
            "expected_sec_uid": "sec-fixture",
            "actual_sec_uid": "sec-fixture",
            "user_id": "123456789",
            "web_rid": None,
            "web_rid_source": None,
        },
    )
    live_probe = stage_b2.DouyinLiveProbe(
        status=DouyinUserLiveStatus(
            user_id="123456789",
            status=1,
            provider_room_id="provider-room",
            observed_at=datetime.now(UTC),
        ),
        room=DouyinLiveRoomIdentity(
            web_rid="352031498645",
            provider_room_id="provider-room",
            status=2,
            anchor_name="fixture anchor",
            anchor_sec_uid="sec-fixture",
            title="fixture live",
            observed_at=datetime.now(UTC),
        ),
        evidence={
            "status_source": "DOUYIN_USER_LIVE_STATUS",
            "status_request_mode": "AUTHORIZED_BROWSER_CONTEXT_API",
            "room_id_source": "DOUYIN_REFLOW",
            "web_rid": "352031498645",
        },
    )
    monkeypatch.setattr(
        stage_b2,
        "_douyin_profile_identity",
        lambda item: profile,
    )
    monkeypatch.setattr(
        stage_b2,
        "_probe_douyin_live",
        lambda item, observed_profile: live_probe,
    )
    monkeypatch.setattr(
        stage_b2,
        "_douyin_stream_data",
        lambda item, live_url, profile: (
            data,
            {
                "platform": "douyin",
                "web_rid": data.web_rid,
            },
            "ttwid=secret",
        ),
    )

    resolved = stage_b2._resolve_douyin(run)

    assert resolved.source.remote_url == "https://media.example/live.flv?token=fixture"
    assert resolved.source.remote_headers()["Cookie"] == "ttwid=secret"
    assert "ttwid=secret" not in repr(resolved.source)
    assert resolved.evidence["web_rid"] == "352031498645"
    assert resolved.evidence["web_rid_source"] == "DOUYIN_REFLOW"
    assert resolved.evidence["status_query"]["status_source"] == "DOUYIN_USER_LIVE_STATUS"
    assert resolved.evidence["selected_protocol"] == "FLV"
    assert resolved.evidence["selected_quality"] == "ORIGIN"


def test_resolve_douyin_stops_before_web_enter_when_uid_status_is_offline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={"expected_sec_uid": "sec-fixture"},
    )
    probe = stage_b2.DouyinLiveProbe(
        status=DouyinUserLiveStatus(
            user_id="123456789",
            status=0,
            observed_at=datetime.now(UTC),
        ),
        room=None,
        evidence={"status_source": "DOUYIN_USER_LIVE_STATUS"},
    )
    monkeypatch.setattr(stage_b2, "_douyin_profile_identity", lambda item: profile)
    monkeypatch.setattr(stage_b2, "_probe_douyin_live", lambda item, observed_profile: probe)
    monkeypatch.setattr(
        stage_b2,
        "_douyin_stream_data",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("web/enter must not run while offline")
        ),
    )

    with pytest.raises(PlatformError) as offline:
        stage_b2._resolve_douyin(run)

    assert offline.value.code == ErrorCode.NOT_LIVE


def test_resolve_douyin_rejects_provider_room_change_before_recording(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={"expected_sec_uid": "sec-fixture"},
    )
    probe = stage_b2.DouyinLiveProbe(
        status=DouyinUserLiveStatus(
            user_id="123456789",
            status=1,
            provider_room_id="provider-room-a",
            observed_at=datetime.now(UTC),
        ),
        room=DouyinLiveRoomIdentity(
            web_rid="352031498645",
            provider_room_id="provider-room-a",
            status=2,
            anchor_sec_uid="sec-fixture",
            observed_at=datetime.now(UTC),
        ),
        evidence={"status_source": "DOUYIN_USER_LIVE_STATUS"},
    )
    stream_data = DouyinWebStreamData(
        web_rid="352031498645",
        provider_room_id="provider-room-b",
        status=2,
        anchor_name="fixture anchor",
        anchor_sec_uid="sec-fixture",
        flv_candidates=(
            DouyinStreamCandidate(
                quality="ORIGIN",
                protocol="FLV",
                access_reference=SecretStr("https://media.example/live.flv"),
            ),
        ),
        observed_at=datetime.now(UTC),
    )
    monkeypatch.setattr(stage_b2, "_douyin_profile_identity", lambda item: profile)
    monkeypatch.setattr(stage_b2, "_probe_douyin_live", lambda item, observed_profile: probe)
    monkeypatch.setattr(
        stage_b2,
        "_douyin_stream_data",
        lambda item, live_url, observed_profile: (
            stream_data,
            {"status": "ROOM_RESOLVED"},
            None,
        ),
    )

    with pytest.raises(PlatformError) as changed:
        stage_b2._resolve_douyin(run)

    assert changed.value.code == ErrorCode.PLATFORM_UNAVAILABLE


def test_douyin_live_uses_authorized_browser_response_interception(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    payload = {
        "data": {
            "user": {"nickname": "fixture", "sec_uid": "sec-fixture"},
            "data": [
                {
                    "id_str": "provider-room-fixture",
                    "status": 0,
                    "title": "offline",
                }
            ],
        }
    }

    class FakeMeter:
        def __init__(self) -> None:
            self.json_history = {"/webcast/room/web/enter/": [payload]}

        def request(self, request: object) -> None:
            return None

        def response(self, response: object) -> None:
            return None

        def payload(self) -> dict[str, Any]:
            return {"business_requests": 1}

    class FakeResponse:
        status = 200
        url = "https://live.douyin.com/webcast/room/web/enter/?web_rid=352031498645&a_bogus=fixture"

    class FakePage:
        def __init__(self) -> None:
            self.handlers: dict[str, list[Any]] = {}

        def on(self, event: str, handler: Any) -> None:
            self.handlers.setdefault(event, []).append(handler)

        def goto(self, url: str, **kwargs: object) -> None:
            assert url == "https://live.douyin.com/352031498645"
            assert kwargs["wait_until"] == "domcontentloaded"
            for handler in self.handlers.get("response", []):
                handler(FakeResponse())

        def wait_for_timeout(self, timeout: int) -> None:
            assert timeout == 500

    class FakeContext:
        def __init__(self) -> None:
            self.page = FakePage()

        def new_page(self) -> FakePage:
            return self.page

        def close(self) -> None:
            return None

    class FakeBrowser:
        def close(self) -> None:
            return None

    monkeypatch.setattr(stage_b2, "RequestMeter", FakeMeter)
    monkeypatch.setattr(stage_b2, "_storage_state", lambda item: {"cookies": []})
    monkeypatch.setattr(stage_b2, "_douyin_cookie_header", lambda item: "ttwid=fixture")
    monkeypatch.setattr(stage_b2, "sync_playwright", lambda: _PlaywrightContext())
    monkeypatch.setattr(stage_b2, "_launch_browser", lambda playwright: FakeBrowser())
    monkeypatch.setattr(
        stage_b2,
        "_new_context",
        lambda browser, storage_state=None: FakeContext(),
    )

    data, evidence, cookie_header = stage_b2._douyin_stream_data(
        run,
        "https://live.douyin.com/352031498645",
        {"expected_sec_uid": "sec-fixture"},
    )

    assert data.web_rid == "352031498645"
    assert data.provider_room_id == "provider-room-fixture"
    assert evidence["web_enter_mode"] == "BROWSER_RESPONSE_INTERCEPTION"
    assert evidence["chromium_used_for_web_enter"] is True
    assert evidence["a_bogus_present"] is True
    assert cookie_header == "ttwid=fixture"


def test_bind_writes_verified_offline_bilibili_room(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.BILIBILI,
        target_url="https://space.bilibili.com/8739477",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    monkeypatch.setattr(
        stage_b2,
        "_bilibili_room_data",
        lambda item: (
            {"live_status": 0},
            {
                "platform": "bilibili",
                "room": {
                    "room_id": 545068,
                    "binding_mode": "AUTO",
                    "room_id_source": "BILIBILI_PROFILE_API",
                },
            },
            "https://live.bilibili.com/545068",
        ),
    )
    monkeypatch.setattr(
        stage_b2,
        "_auth_preflight",
        lambda **_kwargs: {"status": "VALID", "platform": "bilibili"},
    )

    path = stage_b2.bind(run)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["binding_state"] == "VERIFIED"
    assert payload["binding_mode"] == "AUTO"
    assert payload["provider_state"] == "OFFLINE"
    assert payload["room_id"] == 545068
    assert "short_id" not in payload
    assert payload["canonical_url"] == "https://live.bilibili.com/545068"


def test_bind_douyin_polls_uid_status_without_web_rid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={
            "expected_sec_uid": "sec-fixture",
            "actual_sec_uid": "sec-fixture",
            "user_id": "123456789",
            "web_rid": None,
            "web_rid_source": None,
        },
    )
    status = DouyinUserLiveStatus(
        user_id="123456789",
        status=0,
        record_present=False,
        observed_at=datetime.now(UTC),
    )
    monkeypatch.setattr(
        stage_b2,
        "_douyin_profile_identity",
        lambda item: profile,
    )
    monkeypatch.setattr(
        stage_b2,
        "_probe_douyin_live",
        lambda item, observed_profile: stage_b2.DouyinLiveProbe(
            status=status,
            room=None,
            evidence={
                "status_source": "DOUYIN_USER_LIVE_STATUS",
                "live_status": 0,
                "record_present": False,
            },
        ),
    )
    monkeypatch.setattr(
        stage_b2,
        "_auth_preflight",
        lambda **_kwargs: {"status": "VALID", "platform": "douyin"},
    )

    path = stage_b2.bind(run)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["binding_mode"] == "AUTO"
    assert payload["identity_state"] == "VERIFIED"
    assert payload["provider_state"] == "OFFLINE"
    assert payload["status_query_result"] == "OFFLINE"
    assert payload["status_query"]["record_present"] is False
    assert payload["user_id"] == "123456789"
    assert payload["web_rid"] is None
    assert payload["binding_state"] == "UNRESOLVED"
    assert "room_id" not in payload
    assert payload["room_id_source"] is None


def test_bind_douyin_uses_reflow_web_rid_after_live_status(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={
            "expected_sec_uid": "sec-fixture",
            "actual_sec_uid": "sec-fixture",
            "user_id": "123456789",
            "web_rid": None,
            "web_rid_source": None,
        },
    )
    probe = stage_b2.DouyinLiveProbe(
        status=DouyinUserLiveStatus(
            user_id="123456789",
            status=1,
            provider_room_id="987654321",
            observed_at=datetime.now(UTC),
        ),
        room=DouyinLiveRoomIdentity(
            web_rid="352031498645",
            provider_room_id="987654321",
            status=2,
            anchor_sec_uid="sec-fixture",
            observed_at=datetime.now(UTC),
        ),
        evidence={
            "status_source": "DOUYIN_USER_LIVE_STATUS",
            "room_id_source": "DOUYIN_REFLOW",
            "web_rid": "352031498645",
        },
    )
    monkeypatch.setattr(stage_b2, "_douyin_profile_identity", lambda item: profile)
    monkeypatch.setattr(
        stage_b2,
        "_probe_douyin_live",
        lambda item, observed_profile: probe,
    )
    monkeypatch.setattr(
        stage_b2,
        "_auth_preflight",
        lambda **_kwargs: {"status": "VALID", "platform": "douyin"},
    )

    path = stage_b2.bind(run)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["binding_state"] == "VERIFIED"
    assert payload["web_rid"] == "352031498645"
    assert payload["room_id_source"] == "DOUYIN_REFLOW"
    assert payload["provider_state"] == "LIVE"
    assert payload["status_query_result"] == "LIVE"
    assert payload["provider_room_id"] == "987654321"
    assert payload["web_enter_queried_during_bind"] is False


def test_bind_douyin_status_failure_keeps_cached_web_rid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid="352031498645",
        evidence={
            "expected_sec_uid": "sec-fixture",
            "actual_sec_uid": "sec-fixture",
            "user_id": "123456789",
            "web_rid": "352031498645",
            "web_rid_source": "DOUYIN_PROFILE",
        },
    )
    monkeypatch.setattr(stage_b2, "_douyin_profile_identity", lambda item: profile)
    monkeypatch.setattr(
        stage_b2,
        "_probe_douyin_live",
        lambda item, observed_profile: (_ for _ in ()).throw(
            PlatformError(
                ErrorCode.NETWORK_ERROR,
                "status endpoint unavailable",
                retryable=True,
            )
        ),
    )
    monkeypatch.setattr(
        stage_b2,
        "_auth_preflight",
        lambda **_kwargs: {"status": "VALID", "platform": "douyin"},
    )

    path = stage_b2.bind(run)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["binding_state"] == "VERIFIED"
    assert payload["web_rid"] == "352031498645"
    assert payload["provider_state"] == "UNKNOWN"
    assert payload["status_query_error"]["code"] == ErrorCode.NETWORK_ERROR.value


def test_bind_douyin_target_absence_marks_offline_and_keeps_cached_web_rid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid="352031498645",
        evidence={
            "expected_sec_uid": "sec-fixture",
            "actual_sec_uid": "sec-fixture",
            "user_id": "123456789",
            "web_rid": "352031498645",
            "web_rid_source": "DOUYIN_PROFILE",
        },
    )
    monkeypatch.setattr(stage_b2, "_douyin_profile_identity", lambda item: profile)
    monkeypatch.setattr(
        stage_b2,
        "_probe_douyin_live",
        lambda item, observed_profile: stage_b2.DouyinLiveProbe(
            status=DouyinUserLiveStatus(
                user_id="123456789",
                status=0,
                record_present=False,
                observed_at=datetime.now(UTC),
            ),
            room=None,
            evidence={
                "status_source": "DOUYIN_USER_LIVE_STATUS",
                "live_status": 0,
                "record_present": False,
            },
        ),
    )
    monkeypatch.setattr(
        stage_b2,
        "_auth_preflight",
        lambda **_kwargs: {"status": "VALID", "platform": "douyin"},
    )

    path = stage_b2.bind(run)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["binding_state"] == "VERIFIED"
    assert payload["web_rid"] == "352031498645"
    assert payload["provider_state"] == "OFFLINE"
    assert payload["status_query_result"] == "OFFLINE"
    assert payload["status_query"]["record_present"] is False


def test_discover_not_live_preserves_offline_provider_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path,
        approval_reference="offline-test",
    )
    monkeypatch.setattr(
        stage_b2,
        "resolve_source",
        lambda item: (_ for _ in ()).throw(
            PlatformError(
                ErrorCode.NOT_LIVE,
                "target is offline",
                retryable=False,
            )
        ),
    )

    with pytest.raises(PlatformError):
        stage_b2.discover(run)

    payload = json.loads(
        (tmp_path / "douyin-live-discovery-failure.json").read_text(encoding="utf-8")
    )
    assert payload["provider_state"] == "OFFLINE"
    assert payload["error"]["code"] == ErrorCode.NOT_LIVE.value


class _Closable:
    def close(self) -> None:
        return None


class _PlaywrightContext:
    def __enter__(self) -> object:
        return object()

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        return None
