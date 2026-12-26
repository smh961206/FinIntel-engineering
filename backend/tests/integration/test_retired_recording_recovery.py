"""在临时 PG17 验证删除与封存、前缀恢复及整场人工核验的边界。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionLease
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun, ResourceRevision
from finintel.db.session import Database, DatabaseSettings
from finintel.history import delete_record
from finintel.recording import archive_check, automatic, deferred_archive, timeout_tail
from finintel.recording.backfill import backfill
from finintel.recording.diagnostics import diagnose_tail
from finintel.recording.lease import LeaseConflict, PgLeaseStore
from finintel.recording.media_gap_audit import audit_media_gaps
from finintel.recording.reconcile import recover_real_prefix
from finintel.recording.retry import capture_identity
from finintel.recording.spool_backfill import recover_stopped_spool
from finintel.recording.supervisor import _claim

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


async def _interrupted(database: Database, root: Path) -> tuple[UUID, UUID]:
    creator, _, sid = await create_live(database)
    store = PgLeaseStore(database)
    with _claim(root, creator) as (_, lock_id):
        ticket = await store.acquire(
            creator,
            sid,
            {"synthetic": False, "continuous": True, "lock_id": lock_id, "start_ms": 0},
        )
        await store.update(
            ticket,
            {
                "stop_error_stage": "FINALIZE",
                "stop_error_type": "TimeoutExpired",
                "input_capture": {"fixture": True},
            },
            terminal="FAILED",
        )
    async with database.session_factory.begin() as db:
        live = await db.get(LiveSession, sid)
        assert live
        live.state = "INTERRUPTED"
        live.ended_at = datetime.now(UTC)
    return sid, ticket.run_id


async def _delete(database: Database, sid: UUID) -> None:
    async with database.session() as db:
        revision = await db.get(ResourceRevision, ("live_session", str(sid)))
        tag = f'"live-revision-{revision.revision if revision else 0}"'
    await delete_record(database, "live", sid, tag)


def test_delete_during_timeout_check_prevents_archive_reservation(tmp_path: Path) -> None:
    asyncio.run(_timeout(tmp_path))


async def _timeout(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        sid, rid = await _interrupted(database, root)
        loop = asyncio.get_running_loop()

        def delete_while_checking(_: Path, snapshot: RecordingRun) -> dict[str, int]:
            assert snapshot.id == rid
            # checked_boundary 在工作线程上运行。用真实删除事务固定两个操作的顺序。
            asyncio.run_coroutine_threadsafe(_delete(database, sid), loop).result(timeout=5)
            return {"end_ms": 1000}

        with (
            patch.object(timeout_tail, "checked_boundary", side_effect=delete_while_checking),
            pytest.raises(LeaseConflict, match="核验期间已删除"),
        ):
            await timeout_tail.reserve_timeout(database, root, sid, rid)
        async with database.session() as db:
            run = await db.get(RecordingRun, rid)
            assert run
            assert run.state == "INTERRUPTED"
            assert "deferred_archive" not in run.process_info
        with patch.object(timeout_tail, "reserve_timeout") as reserve:
            await timeout_tail.scan_timeout(database, root, None)
            assert all(call.args[-1] != rid for call in reserve.await_args_list)
        with pytest.raises(LeaseConflict, match="已删除的录制"):
            await timeout_tail.reserve_timeout(database, root, sid, rid)
        with pytest.raises(LeaseConflict, match="已删除的录制"):
            await recover_real_prefix(database, root, sid, rid)

        # 模拟旧版本并发留下的失效预约。不能进入独立封存，也不重写原始证据。
        async with database.session_factory.begin() as db:
            run = await db.get(RecordingRun, rid)
            assert run
            run.state = "STOPPED"
            run.process_info = {**run.process_info, "deferred_archive": {"end_ms": 1000}}
        with patch.object(deferred_archive, "finalize_deferred") as finalize:
            await deferred_archive.reconcile_deferred(database, root)
            assert all(call.args[-1] != rid for call in finalize.await_args_list)
        await deferred_archive.finalize_deferred(database, root, rid)
        assert not (root / rid.hex).exists()
    finally:
        await database.dispose()


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_reconnected_session_does_not_restore_deleted_prefix(
    tmp_path: Path, platform: Platform
) -> None:
    asyncio.run(_reconnected(tmp_path, platform))


async def _reconnected(root: Path, platform: Platform) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        sid, rid = await _interrupted(database, root)
        await _delete(database, sid)
        lease = SessionLease(platform, uuid4(), b"fixture", 0, 60)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, sid)
            run = await db.get(RecordingRun, rid)
            assert live
            assert run
            account = await db.get(PlatformAccount, live.account_id)
            assert account
            if platform == "douyin":
                account.platform = platform
                account.web_rid = live.room_id
                account.platform_user_id = "456"
                account.room_id = None
            live.state = "ACTIVE"
            live.ended_at = None
            run.process_info = {
                **run.process_info,
                "auto_identity": capture_identity(account, live, lease),
                "stop_reason": "STORAGE",
            }
        recorder = automatic.AutoRecorder(database, Mock(), Mock(), root, root / "sock", platform)
        with patch.object(automatic, "recover_real_prefix") as recover:
            await recorder(account, lease, sid)
            recover.assert_not_awaited()
            # 对照组保留同一份录制、账号和身份，确保没有因其他前置条件提前退出。
            with patch.object(automatic, "recording_is_retired", return_value=False):
                await recorder(account, lease, sid)
            recover.assert_awaited_once_with(database, root, sid, rid)

        # 重新结束后，旧中断的隐藏标记已不适用，但原目录仍在删除计划内。
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, sid)
            assert live
            live.state = "INTERRUPTED"
            live.ended_at = datetime.now(UTC) + timedelta(seconds=1)
        with pytest.raises(LeaseConflict, match="含已删除"):
            await recover_stopped_spool(database, root, sid, apply=True)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, sid)
            assert live
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
        if platform == "bilibili":
            with pytest.raises(LeaseConflict, match="已删除的录制"):
                await backfill(database, root, sid, {rid: []}, apply=True)
        with pytest.raises(ValueError, match="含已删除"):
            await audit_media_gaps(database, root, sid, apply=True)
        with pytest.raises(ValueError, match="含已删除"):
            await archive_check.audit(database, root, sid, platform=platform)
        async with database.session_factory.begin() as db:
            run = await db.get(RecordingRun, rid)
            assert run
            run.process_info = {**run.process_info, "synthetic": True}
        with pytest.raises(ValueError, match="已删除的录制"):
            await diagnose_tail(database, root, rid)
    finally:
        await database.dispose()
