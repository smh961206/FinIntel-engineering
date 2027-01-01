"""授权中断隔离回归。全程仅有合成账号、游标和录像边界。"""

import asyncio
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.auth.platform_sessions import SessionLease
from finintel.db.models import LiveSession, MonitorCursor, PlatformAccount, RecordingRun
from finintel.recording.archive_check import check_reconnections, retry_launch
from finintel.recording.lease import LeaseConflict, PgLeaseStore, auth_observation
from finintel.recording.playback import LivePlayback, PlaybackSpan
from finintel.recording.retry import AuthRecovery, automatic_retry, capture_identity

NOW = datetime(2027, 1, 1, 3, 0, tzinfo=UTC)
OLD = NOW - timedelta(minutes=15)
PROOF = AuthRecovery(
    OLD + timedelta(seconds=31), NOW - timedelta(seconds=4), NOW - timedelta(seconds=2)
)


def sample() -> tuple[PlatformAccount, LiveSession, SessionLease, str, RecordingRun, MonitorCursor]:
    account = PlatformAccount(
        id=uuid4(),
        creator_id=uuid4(),
        platform="douyin",
        external_uid="u",
        room_binding_revision=3,
        web_rid="123",
    )
    live = LiveSession(
        id=uuid4(),
        creator_id=account.creator_id,
        account_id=account.id,
        room_id=account.web_rid,
        external_session_key="stream",
        state="ACTIVE",
        platform_state="LIVE",
    )
    lease = SessionLease("douyin", uuid4(), b"x" * 32, 0, time.monotonic() + 120, direct=True)
    identity = capture_identity(account, live, lease)
    run = RecordingRun(
        id=uuid4(),
        session_id=live.id,
        run_no=1,
        fence=2,
        state="STOPPED",
        ended_at=OLD,
        process_info=dict(
            auto_identity=identity,
            synthetic=False,
            continuous=True,
            media_requested=True,
            media_started=True,
            manifest="manifest.json",
            stop_reason="AUTH_BLOCKED",
            retry_policy="douyin_enter_v1",
            reconnect_attempt=0,
            start_ms=0,
            last_end_ms=48682,
        ),
    )
    cursor = MonitorCursor(
        account_id=account.id,
        kind="live",
        state="LIVE",
        last_success_at=PROOF.observed,
        cursor_data={
            "session_id": str(live.id),
            "revision": 3,
            "provider_room_id": "stream",
            "probe_started_at": PROOF.started.isoformat(),
            "errors": 0,
            "reason": None,
            "direct_credential": {
                "id": str(lease.credential_id),
                "checked_at": PROOF.checked.isoformat(),
            },
        },
    )
    return account, live, lease, identity, run, cursor


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("manual_stop", True),
        ("continuous", False),
        ("synthetic", True),
        ("media_requested", False),
        ("media_started", False),
        ("manifest", ""),
        ("last_end_ms", 0),
        ("error_code", "fatal"),
        ("continued_from", "prior"),
        ("reconnect_attempt", 1),
        ("retry_policy", "bili_incident_v1"),
        ("stop_reason", "NETWORK"),
        ("deferred_archive", {}),
        ("auto_identity", "rotated"),
    ],
)
def test_not_an_authorized_first_segment(key: str, value: object) -> None:
    _, _, _, identity, run, _ = sample()
    run.process_info[key] = value
    assert automatic_retry(run, identity, NOW, auth_recovery=PROOF) is None


def test_requires_new_auth_then_fresh_probe_and_only_one_successor() -> None:
    _, _, _, identity, run, _ = sample()
    assert automatic_retry(run, identity, NOW) is None
    assert automatic_retry(run, identity, NOW, reviewed_auth=run.id) is None
    for invalid in (
        AuthRecovery(OLD, PROOF.started, PROOF.observed),
        AuthRecovery(PROOF.checked, PROOF.checked, PROOF.observed),
        AuthRecovery(PROOF.checked, PROOF.started, NOW + timedelta(seconds=1)),
        AuthRecovery(PROOF.checked, OLD + timedelta(minutes=2), NOW - timedelta(seconds=76)),
    ):
        assert automatic_retry(run, identity, NOW, auth_recovery=invalid) is None
    run.run_no = 2
    assert automatic_retry(run, identity, NOW, auth_recovery=PROOF) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("session_id", "other"),
        ("revision", 4),
        ("provider_room_id", "other"),
        ("reason", "VERIFY"),
        ("errors", 1),
        ("limited_until", "pending"),
        ("probe_started_at", "bad"),
        ("direct_credential", {}),
    ],
)
def test_stale_or_foreign_cursor(field: str, value: object) -> None:
    a, live, lease, identity, run, cursor = sample()
    cursor.cursor_data[field] = value
    db = Mock(
        execute=AsyncMock(
            return_value=SimpleNamespace(one_or_none=lambda: (a, PROOF.checked, cursor))
        ),
        scalar=AsyncMock(return_value=None),
    )
    assert asyncio.run(auth_observation(db, live, run, identity, lease, lock=False)) is None


@pytest.mark.parametrize(
    "fault", ["none", "drift", "retired", "conflict", "locked", "other_room", "changed_credential"]
)
def test_acquire_and_verify_archive(fault: str) -> None:
    a, live, lease, identity, run, cursor = sample()
    result = Mock()
    result.one_or_none.return_value = (a, PROOF.checked, cursor)
    db = Mock(scalar=AsyncMock(return_value=None), execute=AsyncMock(return_value=result))
    proof = asyncio.run(auth_observation(db, live, run, identity, lease, lock=False))
    assert proof
    assert proof.times() == PROOF.times()
    resume = automatic_retry(run, identity, NOW, auth_recovery=proof)
    assert resume
    assert resume.anchor == run.id
    assert resume.attempt == 1
    database: Any = SimpleNamespace(session=lambda: nullcontext(db))
    store = PgLeaseStore(database, auto_identity=identity, continue_from=run.id, resume=resume)
    db.begin.return_value = nullcontext()
    db.get = AsyncMock(side_effect=[SimpleNamespace(active=True, archived_at=None), live])
    clock = Mock()
    clock.scalar_one.return_value = NOW
    db.execute.side_effect = [clock, result, clock]
    db.scalar.side_effect = [
        None,
        SimpleNamespace(fence=run.fence, expires_at=OLD),
        run.id if fault == "conflict" else None,
        "douyin",
        run,
        run.id if fault == "retired" else None,
        run,
        48682,
        1,
    ]
    if fault == "drift":
        cursor.last_success_at = NOW
    if fault == "locked":
        result.one_or_none.return_value = None
    if fault == "other_room":
        live.room_id = "other"
    if fault == "changed_credential":
        cursor.cursor_data["direct_credential"]["id"] = str(uuid4())
    gap = dict(start_ms=48682, end_ms=948682, reason="DISCONNECT", precision="WALL_CLOCK_ESTIMATE")
    info = dict(
        synthetic=False,
        continuous=True,
        previous_end_ms=48682,
        start_ms=948682,
        gap_reason="DISCONNECT",
        gap_precision="WALL_CLOCK_ESTIMATE",
        gaps=[gap],
    )
    request = store.acquire(a.creator_id, live.id, info)
    if fault != "none":
        with pytest.raises(LeaseConflict):
            asyncio.run(request)
        db.add.assert_not_called()
        return
    ticket = asyncio.run(request)
    dialect: type[Dialect] = postgresql.dialect
    sql = str(db.execute.call_args_list[-2].args[0].compile(dialect=dialect()))
    assert "FOR SHARE OF" in sql
    assert "SKIP LOCKED" in sql
    assert "ciphertext" not in sql
    assert "revoked_at IS NULL" in sql
    assert "platform_credentials.state" in sql
    assert ticket.run_no == 2
    child = db.add.call_args.args[0]
    assert child.process_info["auth_recovery"] == PROOF.times()
    assert "auth_recovery" not in run.process_info
    child.state = "STOPPED"
    child.process_info["media_requested"] = True
    index = LivePlayback(
        session_id=live.id,
        items=[
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=0, end_ms=48682),
            PlaybackSpan(
                kind="GAP",
                segment_id=None,
                start_ms=48682,
                end_ms=948682,
                gap_cause="DISCONNECT",
                gap_precision="WALL_CLOCK_ESTIMATE",
            ),
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=948682, end_ms=960000),
        ],
    )
    assert check_reconnections(index, [run, child], require_automatic=True) == [(48682, 948682)]
    child.process_info.pop("auth_recovery")
    assert not retry_launch(run, child)
    with pytest.raises(ValueError, match="授权恢复"):
        check_reconnections(index, [run, child], require_automatic=True)


@pytest.mark.parametrize("rotated", [False, True])
def test_live_callback_only_hands_off_matching_identity(
    monkeypatch: pytest.MonkeyPatch, rotated: bool
) -> None:
    from dataclasses import replace

    from finintel.recording import automatic

    a, live, lease, identity, run, cursor = sample()
    a.live_enabled = True
    a.room_binding_state = "VERIFIED"
    now = datetime.now(UTC)
    run.ended_at = now - timedelta(minutes=15)
    checked = now - timedelta(minutes=14)
    cursor.last_success_at = now - timedelta(seconds=1)
    cursor.cursor_data["probe_started_at"] = (now - timedelta(seconds=2)).isoformat()
    cursor.cursor_data["direct_credential"] = {
        "id": str(lease.credential_id),
        "checked_at": checked.isoformat(),
    }
    db = Mock(
        get=AsyncMock(side_effect=[a, live]),
        scalar=AsyncMock(side_effect=[run, None]),
        execute=AsyncMock(return_value=SimpleNamespace(one_or_none=lambda: (a, checked, cursor))),
    )
    database: Any = SimpleNamespace(session=lambda: nullcontext(db))
    trial = AsyncMock()
    trial.outgoing = trial.handoff = None
    factory = Mock(return_value=trial)
    monkeypatch.setattr(automatic, "BiliTrial", factory)
    recorder = automatic.AutoRecorder(database, Mock(), Mock(), Mock(), Mock(), "douyin")
    current = replace(lease, digest=b"y" * 32) if rotated else lease
    asyncio.run(recorder(a, current, live.id))
    if rotated:
        factory.assert_not_called()
    else:
        trial.assert_awaited_once_with(a, lease, live.id)
        args = factory.call_args.kwargs
        assert args["auto_identity"] == identity
        assert args["continue_from"] == run.id
        assert args["resume"].attempt == 1
        assert args["resume"].observed_after == checked


def test_expired_lease_and_malformed_proof_fail_closed() -> None:
    from dataclasses import replace

    _, live, lease, identity, run, _ = sample()
    db = Mock()
    expired = replace(lease, deadline=0)
    assert asyncio.run(auth_observation(db, live, run, identity, expired, lock=True)) is None
    db.execute.assert_not_called()
    for value in (None, [], ["stale", None, None], ["", "", ""]):
        assert AuthRecovery.read(value) is None


@pytest.mark.parametrize(
    "code",
    [
        "PERMISSION_DENIED",
        "EXPIRED",
        "REVOKED",
        "LIMITED",
        "UNREADABLE",
        "MISSING",
        "STALE",
        "unexpected",
        "VERIFY",
    ],
)
def test_explicit_or_ambiguous_denial_cannot_be_resumed(code: str) -> None:
    from finintel.auth.platform_sessions import SessionBlocked
    from finintel.recording.bili_trial import auth_stop_detail, stop_reason

    _, _, _, identity, run, _ = sample()
    exc = SessionBlocked(code, platform="douyin", identity=False)
    assert stop_reason(exc) == ("AUTH_BLOCKED", False)
    run.process_info.update(auth_stop_detail(exc))
    if code == "unexpected":
        assert run.process_info["auth_block_kind"] == "OTHER"
    assert automatic_retry(run, identity, NOW, auth_recovery=PROOF) is None


def test_platform_check_stops_live_but_later_same_identity_can_resume() -> None:
    from dataclasses import replace

    from finintel.auth.platform_credentials import ActiveCredential, PlatformCredentialStore
    from finintel.auth.platform_sessions import (
        IdentityAdapter,
        PlatformSessions,
        SessionBlocked,
        Verdict,
    )
    from finintel.auth.poll_errors import VerificationStopped
    from finintel.recording.bili_trial import auth_stop_detail, stop_reason

    async def exercise() -> None:
        a, live, _, _, run, cursor = sample()
        record = ActiveCredential("douyin", uuid4(), "fixture", b"cipher", "VALID", None)
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(return_value=record)
        store.record_check = AsyncMock(return_value=True)
        store.decrypt.return_value = b"fixture"
        adapter = Mock(spec=IdentityAdapter)
        adapter.verify = AsyncMock(side_effect=[VerificationStopped(), Verdict.VALID])
        sessions = PlatformSessions(store, adapter, douyin_direct=True)
        initial = await sessions.acquire_direct("douyin")
        identity = capture_identity(a, live, initial)
        run.process_info["auto_identity"] = identity
        with pytest.raises(SessionBlocked, match="VERIFY"):
            await sessions.acquire("douyin", force=True)
        store.active.return_value = replace(record, state="UNKNOWN")
        with pytest.raises(SessionBlocked, match="VERIFY") as stop:
            await sessions.maintain_recording("douyin", initial)
        assert stop_reason(stop.value) == ("AUTH_BLOCKED", False)
        run.process_info.update(auth_stop_detail(stop.value))
        assert run.process_info["auth_block_kind"] == "IDENTITY_VERIFY"
        assert automatic_retry(run, identity, NOW) is None
        await sessions.acquire("douyin", manual_retry=True)
        store.active.return_value = replace(record, checked_at=PROOF.checked)
        current = await sessions.acquire_direct("douyin")
        assert capture_identity(a, live, current) == identity
        cursor.cursor_data["direct_credential"] = {
            "id": str(record.id),
            "checked_at": PROOF.checked.isoformat(),
        }
        db = Mock(
            execute=AsyncMock(
                return_value=SimpleNamespace(one_or_none=lambda: (a, PROOF.checked, cursor))
            ),
            scalar=AsyncMock(return_value=None),
        )
        proof = await auth_observation(db, live, run, identity, current, lock=False)
        assert proof
        resumed = automatic_retry(run, identity, NOW, auth_recovery=proof)
        assert resumed
        assert resumed.attempt == 1
        assert resumed.anchor == run.id
        assert adapter.verify.await_count == 2

    asyncio.run(exercise())
