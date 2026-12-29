"""直播只读 API 离线验证。模拟数据库响应并检查 PostgreSQL 查询，不连接服务。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.session import Database
from finintel.live_read import _monitor_reason, build_live_router, confirmed_elapsed

DETECTED = datetime(2026, 12, 17, 1, tzinfo=UTC)
CREATOR = uuid4()
PG_DIALECT: type[Dialect] = postgresql.dialect


def row(index: int) -> dict[str, object]:
    return dict(
        id=UUID(int=index),
        creator_id=CREATOR,
        creator_name="测试博主",
        avatar_account_id=None,
        content_id=uuid4(),
        platform="bilibili",
        platform_state="UNKNOWN",
        session_state="ACTIVE",
        recording_state="UNKNOWN",
        started_at=None,
        ended_at=None,
        detected_at=DETECTED,
        recorded_ms=0,
        revision=1,
    )


def api(*, allowed: bool = True) -> tuple[TestClient, MagicMock]:
    database = MagicMock(spec=Database)
    db = MagicMock(spec=AsyncSession)
    db.execute = AsyncMock(return_value=MagicMock())
    db.execute.return_value.mappings.return_value = []
    db.execute.return_value.scalar_one.return_value = 0
    database.session.return_value.__aenter__.return_value = db

    async def require_session() -> None:
        if not allowed:
            raise HTTPException(401, "未登录")

    app = FastAPI()
    app.include_router(build_live_router(database, require_session))
    return TestClient(app), db


def sql(db: MagicMock, index: int = -1) -> str:
    query = db.execute.await_args_list[index].args[0]
    return " ".join(
        str(query.compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})).split()
    )


def test_access_denied_before_lookup() -> None:
    client, db = api(allowed=False)
    assert client.get("/live-sessions", params={"cursor": str(uuid4())}).status_code == 401
    assert client.get(f"/live-sessions/{uuid4()}").status_code == 401
    assert client.get(f"/live-sessions/{uuid4()}/polls").status_code == 401
    db.execute.assert_not_awaited()
    db.scalar.assert_not_awaited()


@pytest.mark.parametrize(
    ("registered", "validation", "expected"),
    [(True, None, 434849), (False, None, None), (True, "PARTIAL", None)],
)
def test_verified_media_excludes_only_in_video_gaps(
    registered: bool, validation: str | None, expected: int | None
) -> None:
    client, db = api()
    info = {
        "input_first_media_at": DETECTED.isoformat(),
        "media_gap_validation": "VERIFIED",
        "media_validation_state": validation,
    }
    db.execute.return_value.mappings.return_value = [
        dict(
            row(1),
            registered=registered,
            recording_state="STOPPED",
            recorded_ms=527253,
            run_info=info,
            quality_runs=[info],
            quality_gaps=[[108769, 138764], [255879, 285879], [352959, 355373], [488346, 518341]],
        )
    ]
    detail = client.get(f"/live-sessions/{UUID(int=1)}").json()
    assert detail["recorded_ms"] == 527253
    assert detail["recording_quality"]["verified_gap_ms"] == 92404
    assert detail["recording_quality"]["video_without_gaps_ms"] == expected


def test_empty_list_missing_detail_and_invalid_cursor() -> None:
    client, db = api()
    assert client.get("/live-sessions").json() == {
        "items": [],
        "next_cursor": None,
        "total_count": 0,
    }
    assert client.get(f"/live-sessions/{uuid4()}").status_code == 404
    db.scalar.return_value = None
    assert client.get("/live-sessions", params={"cursor": str(uuid4())}).status_code == 422
    assert db.execute.await_count == 4


@pytest.mark.parametrize(
    "params",
    [
        {"limit": "0"},
        {"limit": "101"},
        {"cursor": "invalid"},
        {"from": "2026-12-17T12:00:00"},
        {"from": "2026-12-17T09:00:00+08:00", "to": "2026-12-17T01:00:00Z"},
        {"from": "2026-12-18T00:00:00Z", "to": "2026-12-17T00:00:00Z"},
        {"q": "关键词" * 70},
    ],
)
def test_invalid_filters(params: dict[str, str]) -> None:
    client, db = api()
    assert client.get("/live-sessions", params=params).status_code == 422
    db.execute.assert_not_awaited()


def test_pagination_tiebreak_and_half_open_range() -> None:
    client, db = api()
    db.execute.return_value.mappings.return_value = [row(3), row(2), row(1)]
    db.execute.return_value.scalar_one.return_value = 3
    filters = {
        "limit": "2",
        "creator_id": str(CREATOR),
        "from": "2026-12-17T01:00:00Z",
        "to": "2026-12-17T02:00:00Z",
    }
    first = client.get("/live-sessions", params=filters).json()
    assert [r["id"] for r in first["items"]] == [str(UUID(int=i)) for i in (3, 2)]
    assert first["next_cursor"] == str(UUID(int=2))
    query = sql(db, -2)
    assert f"creator_id = '{CREATOR}'" in query
    assert "detected_at >= '2026-12-17 01:00:00+00:00'" in query
    assert "detected_at < '2026-12-17 02:00:00+00:00'" in query
    assert query.endswith("detected_at DESC, finintel.live_sessions.id DESC LIMIT 3")
    db.scalar.return_value = DETECTED
    db.execute.return_value.mappings.return_value = [row(1)]
    second = client.get("/live-sessions", params={**filters, "cursor": first["next_cursor"]}).json()
    assert first["total_count"] == second["total_count"] == 3
    assert second["next_cursor"] is None
    assert second["items"][0]["id"] == str(UUID(int=1))
    query = sql(db, -2)
    assert "detected_at, finintel.live_sessions.id) < (" in query
    assert first["next_cursor"] in query


def test_detail_unknown_and_video_duration_only() -> None:
    client, db = api()
    db.execute.return_value.mappings.return_value = [row(1)]
    data = client.get(f"/live-sessions/{UUID(int=1)}").json()
    assert data["creator_name"] == "测试博主"
    assert data["platform_nickname"] is None
    assert data["avatar_account_id"] is None
    assert data["started_at"] is None
    assert data["recorded_ms"] == 0
    assert data["recording_elapsed_ms"] == 0
    assert data["recording_elapsed_estimate_ms"] is None
    assert data["ai_state"] == "UNKNOWN"
    query = sql(db, 0)
    assert f"live_sessions.id = '{UUID(int=1)}'" in query
    assert "recording_runs.run_no DESC LIMIT 1" in query
    assert "recording_runs.process_info AS run_info" in query
    selected = db.execute.await_args_list[0].args[0].selected_columns.keys()
    assert {"run_id", "run_no", "run_info"}.issubset(selected)
    assert "media_segments.track = 'video'" in query


def test_status_search_accepts_multiple_terms_and_uses_the_displayed_state() -> None:
    client, db = api()
    response = client.get("/live-sessions", params={"q": "直播状态待确认 媒体接收停滞"})
    assert response.status_code == 200
    query = sql(db)
    assert "monitor_cursors" in query
    assert "AS recording_input_stalled" in query
    assert "media_stall_at" in query
    assert "stream_first_media_after_reconnect_at" in query


@pytest.mark.parametrize("stalled", [False, True])
def test_stalled_input_freezes_estimates_without_losing_confirmed_media(stalled: bool) -> None:
    client, db = api()
    now = DETECTED + timedelta(seconds=45)
    db.execute.return_value.mappings.return_value = [
        {
            **row(1),
            "platform_state": "LIVE",
            "recording_state": "RECORDING",
            "recording_input_stalled": stalled,
            "run_info": {"recorded_media_ms": 30000},
            "continuous": True,
            "run_started": DETECTED,
            "run_ended": None,
            "heartbeat_at": now,
            "expires_at": now + timedelta(seconds=10),
            "sampled": now,
            "registered": False,
            "registered_start_ms": None,
            "registered_end_ms": None,
            "origin": "0",
            "checkpoint": "32000",
            "hls_tail": [[32000, 38000, 1234, "a" * 64]],
        }
    ]
    detail = client.get(f"/live-sessions/{UUID(int=1)}").json()
    for data in (detail, client.get("/live-sessions").json()["items"][0]):
        assert data["recording_input_stalled"] is stalled
        assert data["recording_state"] == "RECORDING"
        assert data["recorded_ms"] == 30000
        assert data["recording_elapsed_ms"] == 32000
        assert data["recording_estimate_ms"] == (None if stalled else 36000)
        assert data["recording_elapsed_estimate_ms"] == (None if stalled else 38000)


@pytest.mark.parametrize(("clock", "estimate"), [(140999, None), (141000, 140000)])
def test_long_live_part_estimate_requires_raw_clock_and_keeps_35_second_cap(
    clock: int, estimate: int | None
) -> None:
    client, db = api()
    now = DETECTED + timedelta(seconds=146)
    db.execute.return_value.mappings.return_value = [
        dict(
            row(1),
            platform_state="LIVE",
            recording_state="RECORDING",
            run_info={"input_elapsed_ms": clock},
            continuous=True,
            run_started=DETECTED,
            run_ended=None,
            heartbeat_at=now,
            expires_at=now + timedelta(seconds=10),
            sampled=now,
            registered=False,
            registered_start_ms=None,
            registered_end_ms=None,
            origin="0",
            checkpoint="105000",
            hls_tail=[[105000, 141000, 1234, "a" * 64]],
        )
    ]
    detail = client.get(f"/live-sessions/{UUID(int=1)}").json()
    assert detail["recorded_ms"] == 105000
    assert detail["recording_estimate_ms"] == estimate
    assert detail["recording_elapsed_estimate_ms"] == (141000 if estimate else None)


def retryable_row() -> dict[str, object]:
    now = datetime(2026, 12, 19, 13, 17, 10, tzinfo=UTC)
    identity = "a" * 64
    return {
        **row(1),
        "platform_state": "LIVE",
        "session_state": "ACTIVE",
        "recording_state": "FAILED",
        "recording_stop_reason": "PRECHECK",
        "run_id": uuid4(),
        "run_no": 1,
        "run_started": now - timedelta(seconds=2),
        "run_ended": now - timedelta(seconds=1),
        "sampled": now,
        "run_info": {
            "auto_identity": identity,
            "synthetic": False,
            "continuous": True,
            "retry_policy": "douyin_enter_v1",
            "stop_reason": "PRECHECK",
            "reconnect_attempt": 0,
            "media_requested": True,
            "media_failure": "NETWORK",
            "media_attempts": 1,
        },
    }


def retryable_info() -> dict[str, object]:
    info = retryable_row()["run_info"]
    assert isinstance(info, dict)
    return info


@pytest.mark.parametrize("mixed", [False, True])
def test_retryable_failed_projection_waits_instead_of_terminal_failure(mixed: bool) -> None:
    client, db = api()
    row = retryable_row()
    if mixed:
        assert isinstance(row["run_info"], dict)
        row["run_info"]["douyin_enter_failure"] = "ENTER_NOT_LIVE"
    db.execute.return_value.mappings.return_value = [row]
    data = client.get("/live-sessions").json()["items"][0]
    assert data["recording_state"] == "RETRY_WAIT"
    assert data["recording_stop_reason"] == "PRECHECK"


@pytest.mark.parametrize(
    ("state", "reason", "extra"),
    [
        (
            "INTERRUPTED",
            "FAILURE",
            {
                "stop_reason": "FAILURE",
                "media_requested": True,
                "recovered_video_end_ms": 60000,
                "recoverable_failure": "RecorderProcessFailed",
            },
        ),
        (
            "STOPPED",
            "STREAM_ENDED",
            {"stop_reason": "STREAM_ENDED", "media_requested": True},
        ),
        (
            "FAILED",
            "PRECHECK",
            {"stop_reason": "PRECHECK", "douyin_reflow_failure": "LEASE_STALE"},
        ),
        (
            "FAILED",
            "PRECHECK",
            {"retry_policy": "bili_incident_v1", "precheck_transient": "STATUS_UNAVAILABLE"},
        ),
        (
            "FAILED",
            "PRECHECK",
            {"retry_policy": "douyin_enter_v1", "precheck_transient": "STATUS_UNAVAILABLE"},
        ),
    ],
)
def test_retryable_interrupted_stopped_and_reflow_projection(
    state: str, reason: str, extra: dict[str, object]
) -> None:
    row = retryable_row()
    raw = row["run_info"]
    assert isinstance(raw, dict)
    info = dict(raw)
    for key in ("media_requested", "media_failure", "media_attempts"):
        info.pop(key, None)
    info.update(extra)
    row.update(
        recording_state=state,
        recording_stop_reason=reason,
        run_info=info,
    )
    client, db = api()
    db.execute.return_value.mappings.return_value = [row]
    data = client.get("/live-sessions").json()["items"][0]
    assert data["recording_state"] == "RETRY_WAIT"
    assert data["recording_stop_reason"] == reason


@pytest.mark.parametrize(
    ("state", "platform", "reason"),
    [
        ("ACTIVE", "LIVE", "STREAM_ENDED"),
        ("ACTIVE", "UNKNOWN", "STREAM_ENDED"),
        ("ACTIVE", "LIVE", "OFFLINE"),
        ("SUSPECT_END", "OFFLINE", "TIMEOUT"),
        ("FINALIZING", "UNKNOWN", "TIMEOUT"),
    ],
)
def test_finished_input_does_not_show_automatic_retry(
    state: str, platform: str, reason: str
) -> None:
    row = retryable_row()
    info = row["run_info"]
    assert isinstance(info, dict)
    info.update(stop_reason=reason, media_started=True)
    row.update(
        recording_state="STOPPED",
        session_state=state,
        platform_state=platform,
        recording_stop_reason=reason,
        reconnect_attempt=3,
        recorded_ms=1000,
    )
    client, db = api()
    db.execute.return_value.mappings.return_value = [row]
    data = client.get("/live-sessions").json()["items"][0]
    assert data["recording_state"] == "STOPPED"
    assert data["recording_stop_reason"] == reason


@pytest.mark.parametrize("registered", [False, True])
def test_closed_input_pending_registration_keeps_checkpoint_once(registered: bool) -> None:
    row = retryable_row()
    info = retryable_info()
    info.update(
        stop_reason="STREAM_ENDED", deferred_archive={"kind": "input"}, recorded_media_ms=450514
    )
    row.update(
        recording_state="STOPPED",
        recording_stop_reason="STREAM_ENDED",
        platform_state="UNKNOWN",
        registered=registered,
        recorded_ms=471798 if registered else 0,
        archive_pending=True,
        run_info=info,
    )
    client, db = api()
    db.execute.return_value.mappings.return_value = [row]
    data = client.get("/live-sessions").json()["items"][0]
    assert data["recording_state"] == "STOPPED"
    assert data["recorded_ms"] == (471798 if registered else 450514)
    assert data["recording_estimate_ms"] is None


def test_finished_input_waits_for_new_same_session_live_before_retry_notice() -> None:
    row = retryable_row()
    info = row["run_info"]
    assert isinstance(info, dict)
    info.update(stop_reason="STREAM_ENDED", media_started=True)
    row.update(
        recording_state="STOPPED",
        platform_state="LIVE",
        recording_stop_reason="STREAM_ENDED",
        recorded_ms=1000,
        live_after_stop=True,
    )
    client, db = api()
    db.execute.return_value.mappings.return_value = [row]
    assert client.get("/live-sessions").json()["items"][0]["recording_state"] == "RETRY_WAIT"


def test_recovered_tail_projection_hides_terminal_failure_but_keeps_raw_audit() -> None:
    row = retryable_row()
    row.update(
        session_state="CLOSED",
        ended_at=DETECTED,
        recording_state="INTERRUPTED",
        recording_stop_reason="FAILURE",
        run_info={
            **retryable_info(),
            "stop_reason": "FAILURE",
            "recovered_video_end_ms": 199594,
            "video_tail_recovery": {
                "after_live_end": True,
                "added": 1,
                "end_ms": 199594,
            },
        },
    )
    client, db = api()
    db.execute.return_value.mappings.return_value = [row]
    data = client.get("/live-sessions").json()["items"][0]
    assert data["recording_state"] == "RECOVERED"
    assert data["recording_stop_reason"] is None
    assert row["recording_state"] == "INTERRUPTED"
    assert row["recording_stop_reason"] == "FAILURE"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"session_state": "CLOSED", "ended_at": DETECTED}, "FAILED"),
        (
            {
                "run_info": {
                    **retryable_info(),
                    "media_failure": "FLV_UNAVAILABLE",
                }
            },
            "FAILED",
        ),
    ],
)
def test_terminal_or_closed_failure_is_not_projected_as_retry_wait(
    changes: dict[str, object], expected: str
) -> None:
    client, db = api()
    data = retryable_row()
    info = changes.get("run_info")
    data.update({key: value for key, value in changes.items() if key != "run_info"})
    if isinstance(info, dict):
        data["run_info"] = info
    db.execute.return_value.mappings.return_value = [data]
    assert client.get("/live-sessions").json()["items"][0]["recording_state"] == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(" 平台财经昵称 ", "平台财经昵称"), ("", None), (123, None), ("异常\n值", None)],
)
def test_session_nickname_normalizes_original_account_profile(
    raw: object, expected: str | None
) -> None:
    client, db = api()
    db.execute.return_value.mappings.return_value = [{**row(1), "platform_nickname": raw}]
    data = client.get("/live-sessions").json()["items"][0]
    assert data["creator_name"] == "测试博主"
    assert data["platform_nickname"] == expected
    assert "platform_accounts.id = finintel.live_sessions.account_id" in sql(db, -2)


@pytest.mark.parametrize(
    ("origin", "confirmed", "registered_start", "registered_end", "expected"),
    [
        (20_000, 60_000, None, None, 60_000),
        (363_640, 0, 0, 300_135, 363_640),
        (363_640, 17_985, 0, 300_135, 381_625),
        (80_000, 10_000, 20_000, 80_000, 70_000),
    ],
)
def test_recording_elapsed_includes_recovery_gap(
    origin: int,
    confirmed: int,
    registered_start: int | None,
    registered_end: int | None,
    expected: int,
) -> None:
    assert confirmed_elapsed(origin, confirmed, registered_start, registered_end) == expected


@pytest.mark.parametrize(
    ("reason", "age", "credential", "expected"),
    [
        ("ERROR", 10, "UNKNOWN", "AUTH_CHECKING"),
        (None, 76, "UNKNOWN", "AUTH_CHECKING"),
        (None, None, "UNKNOWN", "AUTH_CHECKING"),
        (None, 76, "VALID", "STALE"),
        (None, 20, "VALID", None),
        ("ERROR", 10, "VALID", "ERROR"),
        ("PAUSED", 120, "UNKNOWN", "PAUSED"),
        ("VERIFY", 120, "UNKNOWN", "VERIFY"),
        ("LIMITED", 120, "UNKNOWN", "LIMITED"),
        ("AUTH", 120, "EXPIRED", "AUTH"),
    ],
)
def test_transient_unknown_credential_has_distinct_monitor_reason(
    reason: str | None,
    age: int | None,
    credential: str,
    expected: str | None,
) -> None:
    now = datetime(2026, 12, 19, 8, 36, 30, tzinfo=UTC)
    last_success = None if age is None else now - timedelta(seconds=age)
    assert _monitor_reason(reason, last_success, now, credential) == expected


@pytest.mark.parametrize(
    ("reason", "age", "expected"),
    [
        (None, 5, None),
        (None, 76, "AUTH_CHECKING"),
        ("ERROR", 5, "AUTH_CHECKING"),
        ("VERIFY", 5, "VERIFY"),
        ("LIMITED", 5, "LIMITED"),
    ],
)
def test_fresh_direct_monitor_observation_is_displayed_during_identity_recheck(
    reason: str | None, age: int, expected: str | None
) -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    assert (
        _monitor_reason(reason, now - timedelta(seconds=age), now, "UNKNOWN", direct_verified=True)
        == expected
    )


def test_transcript_requires_session_and_evidence() -> None:
    path = f"/contents/{uuid4()}/transcript"
    denied, db = api(allowed=False)
    assert denied.get(path).status_code == 401
    db.scalar.assert_not_awaited()
    client, db = api()
    db.scalar.return_value = None
    assert client.get(path).status_code == 404
    db.scalar.return_value = uuid4()
    assert client.get(path, params={"from_ms": 3, "to_ms": 3}).status_code == 422
    assert client.get(path, params={"version_id": str(uuid4())}).status_code == 501
    db.execute.return_value.mappings.return_value = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = [{"anchor_id": None}]
    assert client.get(path).status_code == 503


def test_transcript_pages_and_corrected_text_projection() -> None:
    content = uuid4()
    client, db = api()
    db.scalar.return_value = content
    line = dict(
        id=uuid4(),
        part_no=1,
        sequence_no=1,
        start_ms=1,
        end_ms=1000,
        precision="SEGMENT",
        raw_version_id=uuid4(),
        corrected_version_id=uuid4(),
        anchor_id=uuid4(),
        text="校对稿",
    )
    page = MagicMock()
    page.mappings.return_value.all.return_value = [line, dict(line, id=uuid4(), sequence_no=2)]
    cursor = MagicMock()
    cursor.one_or_none.return_value = (1, 0)
    boundaries = MagicMock()
    boundaries.one_or_none.return_value = (uuid4(), False)
    db.execute.side_effect = [cursor, page, [], boundaries, []]
    response = client.get(
        f"/contents/{content}/transcript",
        params={"limit": 1, "from_ms": 30, "to_ms": 450, "part_no": 1, "cursor": str(uuid4())},
    )
    assert response.status_code == 200
    assert response.json()["next_cursor"] == str(line["id"])
    assert response.json()["items"][0]["text"] == "校对稿"
    assert response.json()["items"][0]["audio_gap_after"] is False
    assert "source_pts" in sql(db, 2)
    assert "recording_gaps" in sql(db, 3)
    assert "schema_version" in sql(db, 4)
    compiled = sql(db, 1)
    assert "end_ms > 30" in compiled
    assert "start_ms < 450" in compiled
    assert "source_anchors.source_version_id = finintel.document_versions.id" in compiled
    assert "coalesce(document_versions_1.body, finintel.document_versions.body)" in compiled


def test_timeline_requires_known_version_and_explicit_gaps() -> None:
    path = f"/contents/{uuid4()}/timeline"
    client, db = api()
    key = uuid4()
    rows = db.execute.return_value
    rows.all.return_value = []
    db.get.return_value = None
    assert client.get(path).status_code == 404
    db.get.return_value = object()
    assert client.get(path, params={"version_id": str(key)}).status_code == 404
    empty = client.get(path)
    assert empty.status_code == 204
    assert not empty.content
    rows.all.return_value = [(key, {}), (uuid4(), {})]
    assert client.get(path).status_code == 409
    db.scalars.return_value = MagicMock()
    db.scalars.return_value.all.return_value = []
    rows.all.return_value = [(key, {})]
    assert client.get(path).status_code == 503
    missing = [{"start_ms": 100, "end_ms": 120, "reason": "断流"}]
    rows.all.return_value = [(key, {"missing_ranges": missing})]
    response = client.get(path, params={"version_id": str(key)})
    assert response.status_code == 200
    assert response.json()["missing_ranges"] == missing
    assert key.hex in sql(db).replace("-", "")


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (None, "UNKNOWN"),
        (["CANCELLED"], "UNKNOWN"),
        (["QUEUED", "SUCCESS"], "PENDING"),
        (["WAITING_BUDGET"], "PENDING"),
        (["FAILED", "RUNNING"], "RUNNING"),
        (["FAILED"], "FAILED"),
        (["FAILED", "SUCCESS"], "FAILED"),
        (["FAILED", "WAITING_AUTH"], "PENDING"),
        (["PARTIAL_SUCCESS", "SUCCESS"], "FAILED"),
        (["RECONCILING", "SUCCESS"], "PENDING"),
        (["SUCCESS"], "SUCCESS"),
    ],
)
def test_detail_document_state(states: list[str] | None, expected: str) -> None:
    client, db = api()
    tasks = [("live_segment.asr", state, uuid4()) for state in states or []]
    db.execute.return_value.mappings.return_value = [row(1)]
    with patch("finintel.live_read.stage_overview", AsyncMock(return_value=([], tasks))):
        result = client.get(f"/live-sessions/{UUID(int=1)}").json()
    assert result["ai_state"] == expected
    assert all(group["state"] != "PARTIAL_SUCCESS" for group in result["task_groups"])


def test_list_checks_only_current_page_and_keeps_failures_by_content() -> None:
    client, db = api()
    first, second, extra = row(3), row(2), row(1)
    db.execute.return_value.mappings.return_value = [first, second, extra]
    db.execute.return_value.__iter__.return_value = [
        (first["content_id"], "live_segment.asr", "SUCCESS", False),
        (first["content_id"], "live_segment.asr", "RECOVERED", False),
        (second["content_id"], "live_segment.asr", "SUCCESS", False),
        (second["content_id"], "live_segment.asr", "FAILED", False),
    ]
    result = client.get("/live-sessions?limit=2").json()
    assert [item["ai_state"] for item in result["items"]] == ["SUCCESS", "FAILED"]
    assert [item["reading_stages"][0]["state"] for item in result["items"]] == [
        "RECOVERED",
        "FAILED",
    ]
    compiled = db.execute.await_args.args[0].compile(dialect=PG_DIALECT())
    assert "SELECT DISTINCT" in str(compiled)
    params = list(compiled.params.values())
    assert [first["content_id"], second["content_id"]] in params
    assert "legacy.final_timeline" in params
    assert "still_empty" in params


def test_detail_quality_distinguishes_receipts_recovery_and_verified_media() -> None:
    client, db = api()

    def stamp(ms: int) -> str:
        return (DETECTED + timedelta(milliseconds=ms)).isoformat()

    runs = [
        dict(
            input_first_media_at=stamp(3071),
            input_last_media_at=stamp(94000),
            media_stall_at=stamp(106522),
            input_protocol="HLS",
            hls_failure="MediaStalled",
            candidate_failures={"DOUYIN:FLV:DNS_FAILED": 1, "DOUYIN:FLV:TCP_FAILED": 2},
        ),
        dict(
            input_first_media_at=stamp(108164),
            input_protocol="FLV",
            candidate_failures={"BILI:FLV:DNS_TEMPORARY_FAILURE": 2},
            stop_error_stage="CAPTURE",
            stop_error_type="OSError",
            stop_error_errno=5,
            last_candidate_failure="BILI:FLV:IPC_TIMEOUT",
        ),
    ]
    db.execute.return_value.mappings.return_value = [
        dict(row(1), quality_runs=runs, quality_gaps=[[100, 450], [300, 600], [900, 920]])
    ]
    quality = client.get(f"/live-sessions/{UUID(int=1)}").json()["recording_quality"]
    assert quality == dict(
        runs=2,
        first_media_ms=3071,
        longest_receipt_interval_ms=14164,
        last_recovery_ms=1642,
        verified_gap_count=2,
        verified_gap_ms=520,
        video_without_gaps_ms=None,
        last_protocol="FLV",
        hls_stalls=1,
        dns_failed_candidates=3,
        incomplete=True,
        stop_error={
            "stage": "CAPTURE",
            "exception_type": "OSError",
            "errno": 5,
            "errno_name": "EIO",
            "ffmpeg_error_code": None,
            "ffmpeg_exit_code": None,
        },
        last_candidate_failure="FLV:IPC_TIMEOUT",
    )
    assert "MEDIA_DISCONTINUITY" in sql(db, 0)
    assert "jsonb_agg" in sql(db, 0)
    assert "recording_quality" not in client.get("/live-sessions").json()["items"][0]
    assert "jsonb_agg" not in sql(db, -2)


def test_quality_unknown_and_within_run_gap() -> None:
    from finintel.recording.quality import summarize

    assert summarize(DETECTED, [], []) is None
    result = summarize(
        DETECTED,
        [
            {"input_first_media_at": "invalid"},
            {
                "input_first_media_at": DETECTED.isoformat(),
                "max_stream_input_gap_ms": 8400,
                "last_stream_input_gap_ms": 400,
                "last_stream_recovery_ms": 120,
            },
        ],
        [],
    )
    assert result
    assert result.incomplete
    assert result.longest_receipt_interval_ms == 8400
    assert result.last_recovery_ms == 120
    assert result.verified_gap_ms == 0


def test_progress_excludes_confirmed_and_unbatched_breaks_even_during_backfill() -> None:
    client, db = api()
    now = DETECTED + timedelta(minutes=8)
    db.execute.return_value.mappings.return_value = [
        {
            **row(1),
            "platform_state": "LIVE",
            "recording_state": "RECORDING",
            "run_info": {"recorded_media_ms": 30000},
            "archive_pending": True,
            "continuous": True,
            "run_started": DETECTED,
            "run_ended": None,
            "heartbeat_at": now,
            "expires_at": now + timedelta(seconds=10),
            "sampled": now,
            "registered": False,
            "registered_start_ms": 0,
            "registered_end_ms": 70048,
            "recorded_ms": 70048,
            "origin": "70593",
            "checkpoint": "505359",
            "hls_tail": [[911522, 917522, 100, "a" * 64]],
        }
    ]
    data = client.get(f"/live-sessions/{UUID(int=1)}").json()
    assert data["recording_validation_state"] == "PENDING"
    assert data["recorded_ms"] == 100048
    assert data["recording_estimate_ms"] == 106048
    assert data["recording_elapsed_ms"] == 505359
    assert data["recording_elapsed_estimate_ms"] == 917522


def test_detail_task_groups_keep_failures_separate_from_summary() -> None:
    client, db = api()
    failed = dict(kind="live_segment.correct", state="FAILED", count=2, task_id=str(UUID(int=2)))
    tasks = [
        ("live_segment.correct", "FAILED", UUID(int=2)),
        ("live_segment.correct", "FAILED", UUID(int=3)),
        ("live.summary", "FAILED", UUID(int=4)),
        ("live.topics", "SUCCESS", UUID(int=5)),
    ]
    db.execute.return_value.mappings.return_value = [row(1)]
    with patch("finintel.live_read.stage_overview", AsyncMock(return_value=([], tasks))):
        data = client.get(f"/live-sessions/{UUID(int=1)}").json()
    assert data["task_groups"] == [failed]
    assert data["ai_state"] == "FAILED"


def test_process_is_session_scoped_and_does_not_expose_raw_metadata() -> None:
    client, db = api()
    runs = [
        dict(
            run_no=1,
            started_at=DETECTED.isoformat(),
            ended_at=(DETECTED + timedelta(seconds=8)).isoformat(),
            input_protocol="FLV",
            input_first_media_at=DETECTED.isoformat(),
            input_last_media_at="bad",
            stop_reason="NETWORK",
            last_candidate_failure="DOUYIN:FLV:DNS_TIMEOUT",
            input_bytes=8192,
            input_parts=2,
            videos={"count": 2, "size": 8000, "first": DETECTED.isoformat()},
            final=True,
            ts_count=0,
            ts_bytes=0,
            media_validation_state="PARTIAL",
            retired=True,
        ),
        dict(
            run_no=2,
            started_at=(DETECTED + timedelta(seconds=10)).isoformat(),
            stream_first_media_after_reconnect_at=(DETECTED + timedelta(seconds=15)).isoformat(),
            input_protocol="private-address",
            last_candidate_failure="DOUYIN:FLV:private-address",
            stop_reason="private-address",
            stop_error_type="https://private-address",
            input_bytes=True,
            ts_count=42,
            deferred=True,
        ),
    ]
    db.execute.return_value.mappings.return_value = [
        dict(row(1), quality_runs=runs, poll_last_success_at=DETECTED)
    ]
    response = client.get(f"/live-sessions/{UUID(int=1)}")
    assert response.status_code == 200
    assert "private-address" not in response.text
    detail = response.json()
    first, second = detail["recording_runs"]
    assert first["run_no"] == 1
    assert second["run_no"] == 2
    assert first["stop_reason"] == "NETWORK"
    assert first["last_at"] is None
    assert first["candidate_failure"] == "FLV:DNS_TIMEOUT"
    assert first["input_parts"] == 2
    assert first["input_bytes"] == 8192
    assert first["mkv_count"] == 2
    assert first["mkv_bytes"] == 8000
    assert first["ts_bytes"] == 0
    assert first["ts_count"] == 0
    assert first["archive"] == "PARTIAL"
    assert first["retired"]
    assert first["first_registered_at"] == detail["poll_last_success_at"]
    assert second["archive"] == "PENDING"
    assert not second["retired"]
    assert second["ts_count"] is None
    assert second["input_bytes"] is None
    assert second["recovered_at"]
    assert second["candidate_failure"] is None
    assert second["stop_reason"] is None
    assert second["protocol"] is None
    query = sql(db, 0)
    assert "media_segments.run_id = finintel.recording_runs.id" in query
    assert "ORDER BY finintel.recording_runs.run_no" in query
    assert "poll_last_success_at" in query
    assert "poll_next_at" in query
    assert "relative_path" not in query


@pytest.mark.parametrize("missing", ["", "registration", "audit", "end"])
def test_closed_independent_recovery_requires_registration_and_matching_evidence(
    missing: str,
) -> None:
    row = retryable_row()
    row.update(
        session_state="CLOSED",
        ended_at=DETECTED,
        recording_state="INTERRUPTED",
        recording_stop_reason="FAILURE",
        registered=missing != "registration",
        recorded_ms=10000,
        run_info={
            "stop_error_stage": "FINALIZE",
            "stop_error_type": "FlvContinuityError",
            "media_validation_state": "PARTIAL",
            "recovered_video_end_ms": 10000,
            "recovered_videos": 1,
            "independent_video_recovery": {
                "after_end": {} if missing == "audit" else {"event_id": 123, "added_ms": 10000},
                "videos": [{"end_ms": 999 if missing == "end" else 10000}],
            },
        },
    )
    client, db = api()
    db.execute.return_value.mappings.return_value = [row]
    data = client.get("/live-sessions").json()["items"][0]
    assert data["recording_state"] == ("INTERRUPTED" if missing else "RECOVERED")
    assert data["recording_validation_state"] == "PARTIAL"
    assert row["recording_state"] == "INTERRUPTED"


@pytest.mark.parametrize("end", [None, False, 0, -1, 10000.0, "10000"])
def test_invalid_recovery_end_cannot_hide_interrupt(end: object) -> None:
    data = retryable_row()
    data.update(
        session_state="CLOSED",
        ended_at=DETECTED,
        recording_state="INTERRUPTED",
        registered=True,
        recorded_ms=10000,
        run_info={
            "recovered_video_end_ms": end,
            "video_tail_recovery": {"after_live_end": True, "added": 1, "end_ms": end},
        },
    )
    client, db = api()
    db.execute.return_value.mappings.return_value = [data]
    assert client.get("/live-sessions").json()["items"][0]["recording_state"] == "INTERRUPTED"
