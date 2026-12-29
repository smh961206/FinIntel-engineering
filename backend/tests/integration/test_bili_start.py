"""在临时库中验证合成启动前检查。拒绝时不创建 FFmpeg 进程。"""

import asyncio
import os
import subprocess
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from live_fixture import create_live, idle_archive_dsn
from sqlalchemy import func, select, update
from test_live_pipeline import synthetic

from finintel.auth.bili_media import serve_media
from finintel.auth.platform_credentials import ActiveCredential, PlatformCredentialStore
from finintel.auth.platform_sessions import (
    IdentityAdapter,
    PlatformSessions,
    SessionBlocked,
    Verdict,
)
from finintel.collection.live_sessions import observe_session
from finintel.collection.rooms import Observation
from finintel.db.models import (
    Creator,
    DomainEvent,
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    RecordingGap,
    RecordingLease,
    RecordingRun,
    ResourceRevision,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_read import session_query
from finintel.live_read import sessions as read_sessions
from finintel.recording.archive_check import audit, check_reconnections
from finintel.recording.bili_capture import capture_bili_fixture
from finintel.recording.bili_trial import BiliTrial, flv_chunks
from finintel.recording.lease import PgLeaseStore
from finintel.recording.monitor import observe_bili_account
from finintel.recording.playback import playback_index
from finintel.recording.preflight import PreflightBlocked, preflight_bili
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor
from finintel.recording.tail import verify_tail

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_reviewed_run_once(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path.resolve(), b"", trial=True, reviewed=True))


def test_bili_permission_review(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path.resolve(), b"", trial=True))


def test_single_bili_trial(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path.resolve(), _flv(22), trial=True, continuation=_flv(74)))


@pytest.mark.parametrize("scenario", ["limit", "offline", "denied", "expired", "credential"])
def test_direct_continuous(tmp_path: Path, scenario: str) -> None:
    asyncio.run(_verify(tmp_path.resolve(), _flv(24), trial=True, direct=scenario))


def _flv(seconds: int) -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-bsf:a",
            "aac_adtstoasc",
            "-f",
            "flv",
            "pipe:1",
        ],
        input=synthetic(seconds),
        capture_output=True,
        check=True,
    ).stdout


def test_guarded_start(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path.resolve(), synthetic(8)))


@pytest.mark.parametrize("takeover", [False, True])
def test_fence_during_final_auth(tmp_path: Path, takeover: bool) -> None:
    asyncio.run(_verify(tmp_path.resolve(), synthetic(2), takeover=takeover))


@pytest.mark.parametrize("pending", ["disable", "deactivate", "unknown"])
def test_pending_target_change(tmp_path: Path, pending: str) -> None:
    asyncio.run(_verify(tmp_path.resolve(), b"", pending=pending))


@pytest.mark.parametrize("change", ["disable", "revoke"])
def test_change_during_spawn(tmp_path: Path, change: str) -> None:
    asyncio.run(_verify(tmp_path.resolve(), synthetic(2), during_spawn=change))


async def _verify(
    root: Path,
    source: bytes,
    *,
    trial: bool = False,
    direct: str | None = None,
    continuation: bytes = b"",
    reviewed: bool = False,
    takeover: bool | None = None,
    pending: str | None = None,
    during_spawn: str | None = None,
) -> None:
    dsn = idle_archive_dsn() if direct == "limit" else os.environ["M004_APP_ASYNC_DSN"]
    database = Database(DatabaseSettings(dsn, pool_size=2 if pending else 1, max_overflow=0))
    try:
        creator, _, session_id = await create_live(database)
        async with database.session() as db:
            account = (
                await db.scalars(
                    select(PlatformAccount).where(PlatformAccount.creator_id == creator)
                )
            ).one()
        store = Mock(spec=PlatformCredentialStore)
        credential = ActiveCredential("bilibili", uuid4(), "fixture", b"fixture", "VALID", None)
        store.active = AsyncMock(return_value=credential)
        store.decrypt.return_value = b"synthetic"
        store.record_check = AsyncMock(return_value=True)
        identity = Mock(spec=IdentityAdapter)
        identity.verify = AsyncMock(return_value=Verdict.VALID)
        sessions = PlatformSessions(store, identity)
        session = Session(session_id, datetime.now(UTC))

        class Adapter:
            calls = 0
            mode = "live"

            async def get_room_play_info(self, room_id: str, state: bytes) -> dict[str, object]:
                self.calls += 1
                assert state == b"synthetic"
                if self.calls == 2:
                    async with database.session_factory.begin() as db:
                        assert await db.scalar(
                            select(RecordingRun.id).where(
                                RecordingRun.session_id == session_id,
                                RecordingRun.state == "STARTING",
                            )
                        )
                        if self.mode == "rebound":
                            await db.execute(
                                update(PlatformAccount)
                                .where(PlatformAccount.id == account.id)
                                .values(
                                    room_binding_revision=PlatformAccount.room_binding_revision + 1
                                )
                            )
                        if self.mode == "ended":
                            await db.execute(
                                update(LiveSession)
                                .where(LiveSession.id == session_id)
                                .values(platform_state="UNKNOWN")
                            )
                if direct == "offline" and self.calls == 2:
                    async with database.session_factory.begin() as db:
                        await db.execute(
                            update(MonitorCursor)
                            .where(MonitorCursor.account_id == account.id)
                            .values(state="OFFLINE")
                        )
                expires = int(datetime.now(UTC).timestamp()) + 600
                if self.mode == "initial" or (self.calls == 2 and self.mode == "expired"):
                    expires -= 900
                codec = {
                    "codec_name": "avc",
                    "drm": False,
                    "current_qn": 80,
                    "base_url": "/test.flv?" if trial else "/test.flv",
                    "url_info": [
                        {
                            "host": "https://test.bilivideo.com"
                            if trial
                            else "https://cdn.example",
                            "extra": ("" if trial else "?") + f"expires={expires}&fixture=private",
                        }
                    ],
                }
                fmt = {"format_name": "flv", "codec": [codec]}
                stream = {"protocol_name": "http_stream", "format": [fmt]}
                return {
                    "code": 0,
                    "data": {
                        "uid": account.external_uid,
                        "room_id": room_id,
                        "live_status": 0 if self.calls == 2 and self.mode == "offline" else 1,
                        "is_hidden": False,
                        "is_locked": False,
                        "encrypted": False,
                        "playurl_info": {"playurl": {"stream": [stream]}},
                    },
                }

        adapter = Adapter()
        if trial:

            async def relay(
                url: str,
                _resolver: object,
                writer: asyncio.StreamWriter,
                *,
                room: str,
                continuous: bool = False,
            ) -> None:
                assert url.startswith("https://test.bilivideo.com/test.flv?")
                assert room == account.room_id
                if direct:
                    assert continuous
                    if adapter.calls == 1:
                        # 首次持续录制没有 continued_from。轮询仍需保留本场游标以供进流复核。
                        async with database.session_factory.begin() as db:
                            owner = await db.get(Creator, creator)
                            cursor = await db.scalar(
                                select(MonitorCursor).where(MonitorCursor.account_id == account.id)
                            )
                            assert owner
                            assert cursor
                            assert await observe_session(
                                db, owner, account, cursor, Observation("LIVE"), datetime.now(UTC)
                            ) == {"session_id": str(session_id)}
                    writer.write(
                        b"403\n" if direct == "denied" and adapter.calls == 2 else b"200\n" + source
                    )
                    await writer.drain()
                    return
                writer.write(
                    b"200\n" + (continuation if continuous else source) if source else b"403\n"
                )
                await writer.drain()

            if direct:
                from dataclasses import replace

                review_id = uuid4() if direct == "limit" else None
                if review_id:
                    async with database.session_factory.begin() as db:
                        db.add(
                            RecordingRun(
                                id=review_id,
                                session_id=session_id,
                                state="FAILED",
                                run_no=1,
                                fence=1,
                                started_at=datetime.now(UTC),
                                ended_at=datetime.now(UTC),
                                process_info={
                                    "continuous": True,
                                    "synthetic": False,
                                    "media_requested": True,
                                },
                            )
                        )

                async with database.session_factory.begin() as db:
                    db.add(
                        MonitorCursor(
                            account_id=account.id,
                            kind="live",
                            state="LIVE",
                            cursor_data={
                                "session_id": str(session_id),
                                "revision": account.room_binding_revision,
                            },
                            last_success_at=datetime.now(UTC),
                        )
                    )

                async def interrupted(*args: Any, **kwargs: Any) -> AsyncIterator[bytes]:
                    try:
                        async for chunk in flv_chunks(*args, **kwargs):
                            yield chunk
                    except asyncio.IncompleteReadError:
                        if direct == "limit" and adapter.calls == 1:
                            raise SessionBlocked("UNKNOWN") from None
                        if direct == "limit" and adapter.calls == 2:
                            raise PreflightBlocked("STATUS_STALE") from None
                        if direct == "limit" and adapter.calls == 3:
                            raise ConnectionResetError from None
                        raise

                with (
                    tempfile.TemporaryDirectory() as directory,
                    patch("finintel.recording.bili_trial.flv_chunks", interrupted),
                    patch("finintel.auth.bili_media.relay", side_effect=relay) as direct_upstream,
                ):
                    path = Path(directory) / "d.sock"
                    async with await serve_media(path, AsyncMock(), session_id, continuous=True):
                        direct_lease = await sessions.acquire("bilibili")
                        capture_live = BiliTrial(
                            session_id,
                            database,
                            sessions,
                            adapter.get_room_play_info,
                            root,
                            path,
                            direct=True,
                            reviewed_run=review_id,
                        )
                        await capture_live(account, direct_lease, uuid4())
                        direct_upstream.assert_not_awaited()
                        await asyncio.gather(
                            *(capture_live(account, direct_lease, session_id) for _ in range(2))
                        )
                        direct_upstream.assert_awaited_once()
                        assert capture_live.disconnected_at
                        assert capture_live.restarts == 1
                        # 重放断流前的 LIVE 回调，不能调用播放接口。
                        await capture_live(account, direct_lease, session_id)
                        assert adapter.calls == 1
                        if direct == "expired":
                            capture_live.disconnected_at -= timedelta(minutes=6)
                        if direct == "credential":
                            direct_lease = replace(direct_lease, credential_id=uuid4())
                        # 超过旧的三次上限后仍须继续：临时中断只计数，不熔断。
                        for _ in range(6):
                            async with database.session_factory.begin() as db:
                                await db.execute(
                                    update(MonitorCursor)
                                    .where(MonitorCursor.account_id == account.id)
                                    .values(last_success_at=datetime.now(UTC))
                                )
                            await capture_live(account, direct_lease, session_id)
                        assert capture_live.used == (direct not in ("limit", "expired"))
                        assert direct_upstream.await_count == {
                            "limit": 7,
                            "expired": 7,
                            "denied": 2,
                        }.get(direct, 1)
                        assert adapter.calls == {
                            "limit": 7,
                            "expired": 7,
                            "offline": 2,
                            "denied": 2,
                        }.get(direct, 1)
                async with database.session() as db:
                    records = (
                        await db.scalars(
                            select(RecordingRun)
                            .where(RecordingRun.session_id == session_id)
                            .order_by(RecordingRun.run_no)
                        )
                    ).all()
                    if review_id:
                        assert records[0].state == "FAILED"
                        assert records[1].process_info["reviewed_run"] == str(review_id)
                        records = records[1:]
                    assert len(records) == {
                        "limit": 7,
                        "expired": 7,
                        "offline": 2,
                        "denied": 2,
                    }.get(direct, 1)
                    assert all(r.ended_at for r in records)
                    assert records[0].process_info["last_end_ms"] > 22000
                    assert records[0].process_info["continuous"] is True
                    assert records[0].state == "STOPPED"
                    if direct == "limit":
                        assert capture_live.restarts == 7
                        assert [r.process_info["stop_reason"] for r in records] == [
                            "AUTH_UNKNOWN",
                            "STATUS_STALE",
                            "NETWORK",
                            "STREAM_ENDED",
                            "STREAM_ENDED",
                            "STREAM_ENDED",
                            "STREAM_ENDED",
                        ]
                        assert [r.process_info["reconnect_attempt"] for r in records] == [
                            0,
                            1,
                            2,
                            3,
                            4,
                            5,
                            6,
                        ]
                        (view,) = await read_sessions(
                            db, session_query().where(LiveSession.id == session_id)
                        )
                        assert view.reconnect_attempt == 6
                        assert view.recording_stop_reason == "STREAM_ENDED"
                        assert all(r.state == "STOPPED" for r in records)
                        gaps = (
                            await db.scalars(
                                select(RecordingGap).where(RecordingGap.session_id == session_id)
                            )
                        ).all()
                        assert len(gaps) == 6
                        assert all(g.reason == "DISCONNECT" for g in gaps)

                    elif direct == "denied":
                        assert records[-1].state == "PERMISSION_REVIEW"
                    elif direct == "offline":
                        assert records[-1].state == "FAILED"
                        assert "pid" not in records[-1].process_info
                if direct == "limit":
                    timeline = await playback_index(database, session_id)
                    assert (
                        len(check_reconnections(timeline, list(records), require_automatic=True))
                        == 6
                    )
                    async with database.session_factory.begin() as db:
                        owner = await db.get(Creator, creator)
                        cursor = await db.scalar(
                            select(MonitorCursor).where(MonitorCursor.account_id == account.id)
                        )
                        assert owner
                        assert cursor
                        if not await db.get(ResourceRevision, ("live_session", str(session_id))):
                            db.add(
                                ResourceRevision(
                                    resource_type="live_session",
                                    resource_key=str(session_id),
                                    revision=1,
                                )
                            )
                            await db.flush()
                        now = datetime.now(UTC)
                        # 已有 119 秒离线，未知观测打断确认，须重新连续满 120 秒。
                        previous_check = now - timedelta(seconds=1)
                        for delay in (0, 60, 119, 120, 121, 181, 240, 241):
                            at = now + timedelta(seconds=delay)
                            cursor.cursor_data = {
                                **cursor.cursor_data,
                                "checked": previous_check.isoformat(),
                            }
                            previous_check = at
                            observation = Observation("UNKNOWN" if delay == 120 else "OFFLINE")
                            result = await observe_session(
                                db, owner, account, cursor, observation, at
                            )
                            # 与 LivePoll 的写回一致，未知观测保留上次已知状态。
                            cursor.state = observation.status
                            if observation.status != "UNKNOWN":
                                cursor.last_success_at = at
                            cursor.cursor_data = {
                                **result,
                                "revision": account.room_binding_revision,
                                "checked": at.isoformat(),
                                "last_known": "OFFLINE"
                                if observation.status == "OFFLINE"
                                else cursor.cursor_data.get("last_known"),
                            }
                            live = await db.get(LiveSession, session_id)
                            assert live
                            expected = {120: "ACTIVE", 241: "CLOSED"}.get(delay, "SUSPECT_END")
                            assert live.state == expected
                        events = (
                            await db.scalars(
                                select(DomainEvent).where(
                                    DomainEvent.object_id == session_id,
                                    DomainEvent.topic == "live.ended",
                                )
                            )
                        ).all()
                        assert len(events) == 1
                        assert events[0].payload["recorded_ms"] == sum(
                            r.process_info["last_end_ms"] - r.process_info["start_ms"]
                            for r in records
                        )
                    # 仅合成 FLV 和临时数据库，提交后走完整只读核验及逐片解码。
                    assert await audit(database, root, session_id, require_disconnect=True) == 0
                return

            with (
                tempfile.TemporaryDirectory() as directory,
                patch("finintel.auth.bili_media.relay", side_effect=relay) as upstream,
            ):
                path = Path(directory) / "b.sock"
                async with await serve_media(path, AsyncMock(), session_id):
                    trial_lease = await sessions.acquire("bilibili")
                    rejected = uuid4()
                    async with database.session_factory.begin() as db:
                        db.add(
                            RecordingRun(
                                id=rejected,
                                session_id=session_id,
                                state="FAILED",
                                run_no=1,
                                fence=1,
                                started_at=datetime.now(UTC),
                                ended_at=datetime.now(UTC),
                                process_info={
                                    "synthetic": False,
                                    **({"media_requested": True} if reviewed else {}),
                                },
                            )
                        )
                    if reviewed:
                        await BiliTrial(
                            session_id,
                            database,
                            sessions,
                            adapter.get_room_play_info,
                            root,
                            path,
                            reviewed_run=uuid4(),
                        )(account, trial_lease, session_id)
                        assert adapter.calls == 0
                    action = BiliTrial(
                        session_id,
                        database,
                        sessions,
                        adapter.get_room_play_info,
                        root,
                        path,
                        rejected_preflight=None if reviewed else rejected,
                        reviewed_run=rejected if reviewed else None,
                    )
                    await action(account, trial_lease, uuid4())
                    assert not action.used
                    await action(account, trial_lease, session_id)
                    await action(account, trial_lease, session_id)
                    await BiliTrial(
                        session_id,
                        database,
                        sessions,
                        adapter.get_room_play_info,
                        root,
                        path,
                        reviewed_run=rejected if reviewed else None,
                    )(account, trial_lease, session_id)
                    upstream.assert_awaited_once()
            assert adapter.calls == 1
            async with database.session() as db:
                trial_run = (
                    await db.scalars(
                        select(RecordingRun).where(
                            RecordingRun.session_id == session_id,
                            RecordingRun.run_no == 2,
                        )
                    )
                ).one()
                if reviewed:
                    assert trial_run.process_info["reviewed_run"] == str(rejected)
                if not source:
                    assert trial_run.state == "PERMISSION_REVIEW"
                    assert trial_run.process_info["error_code"] == "PERMISSION_DENIED"
                    assert trial_run.ended_at
                    assert "pid" not in trial_run.process_info
                    live_after = await db.get(LiveSession, session_id)
                    assert live_after
                    assert live_after.platform_state == "LIVE"
                    assert live_after.state == "ACTIVE"
                    assert not (root / trial_run.id.hex).exists()
                    return
                assert trial_run.state == "STOPPED"
                assert trial_run.process_info["media_requested"] is True
                assert trial_run.process_info["synthetic"] is False
                assert 19000 <= trial_run.process_info["last_end_ms"] <= 20500
                assert "fixture" not in str(trial_run.process_info)
                assert (root / trial_run.id.hex / "video-000000.mkv").stat().st_size > 0
            if continuation:
                async with database.session_factory.begin() as db:
                    db.add(
                        MonitorCursor(
                            account_id=account.id,
                            kind="live",
                            state="LIVE",
                            cursor_data={
                                "session_id": str(session_id),
                                "revision": account.room_binding_revision,
                            },
                            last_success_at=datetime.now(UTC),
                        )
                    )
                    await db.execute(
                        update(RecordingRun)
                        .where(RecordingRun.id == trial_run.id)
                        .values(
                            ended_at=datetime.now(UTC) - timedelta(seconds=30),
                            started_at=datetime.now(UTC) - timedelta(seconds=51),
                        )
                    )
                with (
                    tempfile.TemporaryDirectory() as directory,
                    patch("finintel.auth.bili_media.relay", side_effect=relay) as more,
                ):
                    path = Path(directory) / "c.sock"
                    async with await serve_media(path, AsyncMock(), session_id, continuous=True):
                        for attempt in range(2):
                            current = BiliTrial(
                                session_id,
                                database,
                                sessions,
                                adapter.get_room_play_info,
                                root,
                                path,
                                continue_from=trial_run.id,
                            )
                            await current(account, trial_lease, session_id)
                            if attempt == 0:
                                reconnect = current
                        more.assert_awaited_once()
                        assert reconnect.restarts == 1
                        async with database.session_factory.begin() as db:
                            await db.execute(
                                update(MonitorCursor)
                                .where(MonitorCursor.account_id == account.id)
                                .values(last_success_at=datetime.now(UTC))
                            )
                        await reconnect(account, trial_lease, session_id)
                        assert more.await_count == 2
                async with database.session() as db:
                    latest = (
                        await db.scalars(
                            select(RecordingRun).where(
                                RecordingRun.session_id == session_id, RecordingRun.run_no == 3
                            )
                        )
                    ).one()
                    assert latest.state == "STOPPED"
                    assert latest.process_info["last_end_ms"] > 120000
                    assert (
                        len(
                            (
                                await db.scalars(
                                    select(MediaSegment).where(MediaSegment.run_id == latest.id)
                                )
                            ).all()
                        )
                        == 2
                    )
                    gap = (
                        await db.scalars(
                            select(RecordingGap).where(
                                RecordingGap.session_id == session_id,
                                RecordingGap.reason == "CAPTURE_PAUSE",
                            )
                        )
                    ).first()
                    assert gap
                    assert gap.precision == "WALL_CLOCK_ESTIMATE"
                    assert gap.start_ms == trial_run.process_info["last_end_ms"]
                    assert gap.end_ms == latest.process_info["start_ms"]
                    assert gap.reason == "CAPTURE_PAUSE"
                    resumed = (
                        await db.scalars(
                            select(RecordingRun).where(
                                RecordingRun.session_id == session_id, RecordingRun.run_no == 4
                            )
                        )
                    ).one()
                    assert resumed.state == "STOPPED"
                    assert resumed.process_info["continued_from"] == str(latest.id)
                index = await playback_index(database, session_id)
                assert [span.kind for span in index.items] == [
                    "VIDEO",
                    "GAP",
                    "VIDEO",
                    "VIDEO",
                    "GAP",
                    "VIDEO",
                    "VIDEO",
                ]
                pause, before, lost, after = (index.items[i] for i in (1, 3, 4, 5))
                assert pause.gap_cause == "CAPTURE_PAUSE"
                assert lost.gap_cause == "DISCONNECT"
                assert pause.gap_precision == lost.gap_precision == "WALL_CLOCK_ESTIMATE"
                assert before.end_ms == lost.start_ms == latest.process_info["last_end_ms"]
                assert after.start_ms == lost.end_ms == resumed.process_info["start_ms"]
                assert lost.end_ms is not None
                assert lost.end_ms > lost.start_ms
                # 模拟最终清单已提交、分片尚未登记时的恢复。
                resumed.process_info = {
                    **resumed.process_info,
                    # 首次滚动提交前只存在最终清单摘要，末尾不足五片的批次尚未发布。
                    "audio_batches": 0,
                    "pending_final_sha256": resumed.process_info["manifest_sha256"],
                }
                tail = await asyncio.to_thread(verify_tail, root, resumed)
                assert tail.gaps == resumed.process_info["gaps"]
                assert tail.final["audio_batches"] > 0
            return
        if during_spawn:
            children: list[asyncio.subprocess.Process] = []
            spawn = asyncio.create_subprocess_exec

            async def track_child(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
                if during_spawn == "disable":
                    async with database.session_factory.begin() as db:
                        await db.execute(
                            update(PlatformAccount)
                            .where(PlatformAccount.id == account.id)
                            .values(live_enabled=False)
                        )
                else:
                    store.active.return_value = None
                child = await spawn(*args, **kwargs)
                children.append(child)
                return child

            error = "TARGET_STALE" if during_spawn == "disable" else "LEASE_STALE"
            with (
                patch("asyncio.create_subprocess_exec", track_child),
                patch.object(
                    RecorderSupervisor, "_feed", autospec=True, side_effect=RecorderSupervisor._feed
                ) as feed,
                pytest.raises(PreflightBlocked, match=error),
            ):
                await capture_bili_fixture(
                    database, sessions, adapter, root, session, creator, source, start_ms=0
                )
            feed.assert_not_awaited()
            assert len(children) == 1
            assert children[0].returncode is not None
            assert adapter.calls == 2
            async with database.session() as db:
                failed = (
                    await db.scalars(
                        select(RecordingRun).where(RecordingRun.session_id == session_id)
                    )
                ).one()
                assert failed.state == "FAILED"
                assert failed.ended_at
                assert not list((root / failed.id.hex).iterdir())
            return

        if pending:
            previous = await observe_bili_account(
                database, sessions, adapter, account.id, datetime.now(UTC)
            )
            ticket = await PgLeaseStore(database).acquire(
                creator, session_id, {"synthetic": True, "start_ms": 0}
            )
            # 第二条连接保留未提交的修改，复核应立即拒绝，不能等待写事务。
            async with database.session() as writer:
                if pending == "disable":
                    await writer.execute(
                        update(PlatformAccount)
                        .where(PlatformAccount.id == account.id)
                        .values(live_enabled=False)
                    )
                elif pending == "deactivate":
                    await writer.execute(
                        update(Creator).where(Creator.id == creator).values(active=False)
                    )
                else:
                    await writer.execute(
                        update(LiveSession)
                        .where(LiveSession.id == session_id)
                        .values(platform_state="UNKNOWN")
                    )
                async with asyncio.timeout(3):
                    with pytest.raises(PreflightBlocked, match="TARGET_STALE"):
                        await preflight_bili(database, sessions, adapter, ticket, previous)
                await writer.rollback()
            await preflight_bili(database, sessions, adapter, ticket, previous)
            return

        if takeover is not None:
            waiting = asyncio.Event()
            resume = asyncio.Event()
            reads = 0

            async def read_credential(platform: str) -> ActiveCredential:
                nonlocal reads
                assert platform == "bilibili"
                if adapter.calls == 2:
                    reads += 1
                    # 响应后先检查轮询租约，再做最后一次授权查询。
                    if reads == 2:
                        waiting.set()
                        await resume.wait()
                return credential

            store.active.side_effect = read_credential

            async def contender() -> None:
                await waiting.wait()
                async with database.session_factory.begin() as db:
                    lease = (
                        await db.scalars(
                            select(RecordingLease).where(RecordingLease.creator_id == creator)
                        )
                    ).one()
                    old_fence = lease.fence
                    old = (
                        await db.scalars(
                            select(RecordingRun).where(RecordingRun.session_id == session_id)
                        )
                    ).one()
                    lease.expires_at = datetime.now(UTC) - timedelta(seconds=1)
                    if takeover:
                        # 合成已完成旧代对账的数据库状态，不启动第二个进程。
                        old.state = "FAILED"
                        old.ended_at = datetime.now(UTC)
                if takeover:
                    ticket = await PgLeaseStore(database).acquire(
                        creator, session_id, {"synthetic": True, "start_ms": 0}
                    )
                    assert ticket.fence > old_fence
                resume.set()

            with patch("asyncio.create_subprocess_exec") as spawn:
                async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                    group.create_task(contender())
                    with pytest.raises(PreflightBlocked, match="TARGET_STALE"):
                        await capture_bili_fixture(
                            database, sessions, adapter, root, session, creator, source, start_ms=0
                        )
                spawn.assert_not_awaited()
            async with database.session() as db:
                runs = (
                    await db.scalars(
                        select(RecordingRun)
                        .where(RecordingRun.session_id == session_id)
                        .order_by(RecordingRun.run_no)
                    )
                ).all()
                lease = (
                    await db.scalars(
                        select(RecordingLease).where(RecordingLease.creator_id == creator)
                    )
                ).one()
                assert len(runs) == (2 if takeover else 1)
                assert all(not (root / r.id.hex).exists() for r in runs)
                assert runs[-1].state == "STARTING"
                assert runs[-1].ended_at is None
                assert lease.owner_id == str(runs[-1].id)
                assert lease.fence == runs[-1].fence
                assert (lease.expires_at > datetime.now(UTC)) == takeover
            return

        with pytest.raises(PreflightBlocked, match="SESSION_UNAVAILABLE"):
            await capture_bili_fixture(
                database, sessions, adapter, root, session, uuid4(), source, start_ms=0
            )
        assert adapter.calls == 0
        for mode in ("initial", "expired", "offline", "rebound", "ended"):
            adapter.mode, adapter.calls = mode, 0
            with patch("asyncio.create_subprocess_exec") as spawn:
                with pytest.raises(PreflightBlocked):
                    await capture_bili_fixture(
                        database,
                        sessions,
                        adapter,
                        root,
                        session,
                        creator,
                        source,
                        start_ms=0,
                    )
                spawn.assert_not_awaited()
            assert adapter.calls == (1 if mode == "initial" else 2)
            async with database.session_factory.begin() as db:
                runs = (
                    await db.scalars(
                        select(RecordingRun).where(RecordingRun.session_id == session_id)
                    )
                ).all()
                if mode == "initial":
                    assert not runs
                else:
                    assert runs
                    assert all(run.state == "FAILED" and run.ended_at for run in runs)
                    assert all(not (root / run.id.hex).exists() for run in runs)
                assert not await db.scalar(
                    select(RecordingLease.owner_id).where(
                        RecordingLease.creator_id == creator,
                        RecordingLease.expires_at > func.clock_timestamp(),
                    )
                )
                if mode == "ended":
                    await db.execute(
                        update(LiveSession)
                        .where(LiveSession.id == session_id)
                        .values(platform_state="LIVE")
                    )

        adapter.mode, adapter.calls = "live", 0
        capture = await capture_bili_fixture(
            database, sessions, adapter, root, session, creator, source, start_ms=0
        )
        assert adapter.calls == 2
        assert capture.videos[0].path.stat().st_size > 0
        async with database.session() as db:
            run = await db.get(RecordingRun, capture.run_id)
            assert run
            assert run.state == "RECONNECT_WAIT"
            assert "private" not in str(run.process_info)
    finally:
        await database.dispose()
