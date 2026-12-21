"""同一博主双平台同时建场、开录、封存及独立管理的 PG17/FFmpeg 回归。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live, synthetic
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from finintel.collection.accounts import set_account_live
from finintel.collection.after_live import apply_after_live, configure, pending
from finintel.collection.creator_api import detail
from finintel.collection.creator_models import AfterLive
from finintel.collection.creator_query import account_views
from finintel.collection.live_control import release_monitor
from finintel.db.models import (
    Content,
    Creator,
    LiveSession,
    MonitorCursor,
    PlatformAccount,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.lease import LeaseConflict, PgLeaseStore, Ticket
from finintel.recording.rolling import RollingPolicy
from finintel.recording.session import Session
from finintel.recording.supervisor import Capture, FeedGuard, RecorderSupervisor, _claim

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


async def dual_live(database: Database) -> tuple[UUID, UUID, UUID, UUID, UUID]:
    creator, _, bili = await create_live(database)
    douyin, account, content = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    async with database.session_factory.begin() as db:
        first = await db.get(LiveSession, bili)
        assert first
        db.add(
            PlatformAccount(
                id=account,
                creator_id=creator,
                platform="douyin",
                external_uid=str(account),
                web_rid="456",
                platform_user_id="789",
                room_binding_state="VERIFIED",
                live_enabled=True,
            )
        )
        db.add(
            Content(id=content, creator_id=creator, kind="live", title="抖音合成流", state="active")
        )
        await db.flush()
        db.add(
            LiveSession(
                id=douyin,
                creator_id=creator,
                account_id=account,
                content_id=content,
                room_id="456",
                state="ACTIVE",
                platform_state="LIVE",
                detected_at=now,
                clock_origin_at=now,
            )
        )
        for aid, sid in ((first.account_id, bili), (account, douyin)):
            db.add(
                MonitorCursor(
                    account_id=aid, kind="live", state="LIVE", cursor_data={"session_id": str(sid)}
                )
            )
        return creator, bili, douyin, first.account_id, account


def test_dual_platform_recording(tmp_path: Path) -> None:
    async def exercise() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            creator, bili, douyin, bili_account, dy_account = await dual_live(database)
            store = PgLeaseStore(database)
            entered: set[UUID] = set()
            ready = asyncio.Event()
            go = asyncio.Event()
            douyin_fed = asyncio.Event()
            finish_douyin = asyncio.Event()

            class PausedDouyinRecorder(RecorderSupervisor):
                async def _feed(self, process: asyncio.subprocess.Process, source: bytes) -> None:
                    stream = process.stdin
                    assert stream is not None
                    prefix = 188 * 100
                    stream.write(source[:prefix])
                    await stream.drain()
                    douyin_fed.set()
                    await finish_douyin.wait()
                    await super()._feed(process, source[prefix:])

            async def wait_for_douyin() -> None:
                await douyin_fed.wait()

            async def prepared(ticket: Ticket) -> FeedGuard | None:
                entered.add(ticket.session_id)
                if entered == {bili, douyin}:
                    ready.set()
                await go.wait()
                return wait_for_douyin if ticket.session_id == bili else None

            async def capture(sid: UUID, source: bytes) -> Capture:
                supervisor = PausedDouyinRecorder if sid == douyin else RecorderSupervisor
                return await supervisor(
                    tmp_path, store, rolling=RollingPolicy(readrate=8, feed_parts=8)
                ).capture(
                    Session(sid, datetime.now(UTC)),
                    creator,
                    source,
                    start_ms=0,
                    before_start=prepared,
                )

            async with asyncio.TaskGroup() as group:
                first = group.create_task(capture(bili, synthetic(2, frequency=440)))
                second = group.create_task(capture(douyin, synthetic(16, frequency=520)))
                try:
                    await asyncio.wait_for(ready.wait(), timeout=10)
                    async with database.session() as db:
                        leases = (
                            await db.scalars(
                                select(RecordingLease).where(RecordingLease.creator_id == creator)
                            )
                        ).all()
                        assert {
                            (lease.account_id, lease.session_id, lease.fence) for lease in leases
                        } == {(bili_account, bili, 1), (dy_account, douyin, 1)}
                        accounts = (
                            await db.scalars(
                                select(PlatformAccount).where(PlatformAccount.creator_id == creator)
                            )
                        ).all()
                        assert {
                            view.recording_session_id for view in await account_views(db, accounts)
                        } == {bili, douyin}
                        assert (await detail(db, creator)).active_session_id in (bili, douyin)
                        with (
                            pytest.raises(LeaseConflict, match="持锁"),
                            _claim(tmp_path, bili_account),
                        ):
                            pytest.fail("重复开录未被 B 站账号锁阻止")
                        with (
                            pytest.raises(LeaseConflict, match="持锁"),
                            _claim(tmp_path, dy_account),
                        ):
                            pytest.fail("重复开录未被抖音账号锁阻止")
                        with pytest.raises(ValueError, match="正在录制"):
                            await release_monitor(db, creator)
                    with pytest.raises(LeaseConflict, match="租约仍有效"):
                        await store.acquire(creator, bili, {"synthetic": True, "start_ms": 0})
                finally:
                    go.set()
                try:
                    await first
                    async with database.session_factory.begin() as db:
                        await db.get(Creator, creator, with_for_update=True)
                        row = await db.get(PlatformAccount, bili_account, with_for_update=True)
                        assert row
                        await set_account_live(db, row, False)
                        remaining = await db.get(LiveSession, douyin)
                        assert remaining
                        assert remaining.state == "ACTIVE"
                        other_run = await db.scalar(
                            select(RecordingRun).where(RecordingRun.session_id == douyin)
                        )
                        assert other_run
                        assert other_run.ended_at is None
                        assert other_run.process_info.get("pid")
                        assert second.done() is False
                finally:
                    finish_douyin.set()
            assert first.result().run_id != second.result().run_id
            assert first.result().videos
            assert second.result().videos
            async with database.session_factory.begin() as db:
                runs = (
                    await db.scalars(
                        select(RecordingRun).where(RecordingRun.session_id.in_([bili, douyin]))
                    )
                ).all()
                assert len(runs) == 2
                assert all(run.state == "RECONNECT_WAIT" and run.ended_at for run in runs)
                assert {run.process_info["lock_account_id"] for run in runs} == {
                    str(bili_account),
                    str(dy_account),
                }
                await db.get(Creator, creator, with_for_update=True)
                row = await db.get(PlatformAccount, bili_account, with_for_update=True)
                assert row
                await set_account_live(db, row, False)
                closed = await db.get(LiveSession, bili)
                remaining = await db.get(LiveSession, douyin)
                assert closed
                assert remaining
                assert closed.state == "INTERRUPTED"
                assert remaining.state == "ACTIVE"
                second_row = await db.get(PlatformAccount, dy_account, with_for_update=True)
                assert second_row
                await set_account_live(db, second_row, False)
        finally:
            await database.dispose()

    asyncio.run(exercise())


def test_dual_platform_after_live_and_database_guards() -> None:
    async def exercise() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            creator, bili, douyin, bili_account, dy_account = await dual_live(database)
            async with database.session_factory.begin() as db:
                owner = await db.get(Creator, creator, with_for_update=True)
                first = await db.get(LiveSession, bili)
                other = await db.get(LiveSession, douyin)
                first_account = await db.get(PlatformAccount, bili_account)
                other_account = await db.get(PlatformAccount, dy_account)
                assert owner
                assert first
                assert other
                assert first_account
                assert other_account
                now = datetime.now(UTC)
                with pytest.raises(IntegrityError):  # noqa: PT012 - savepoint must roll back
                    async with db.begin_nested():
                        new_content = Content(
                            creator_id=creator, kind="live", title="重复场次", state="active"
                        )
                        db.add(new_content)
                        await db.flush()
                        db.add(
                            LiveSession(
                                content_id=new_content.id,
                                creator_id=creator,
                                account_id=bili_account,
                                room_id="123",
                                platform_state="LIVE",
                                state="ACTIVE",
                                detected_at=now,
                                clock_origin_at=now,
                            )
                        )
                        await db.flush()
                with pytest.raises(IntegrityError):  # noqa: PT012 - savepoint must roll back
                    async with db.begin_nested():
                        db.add(
                            RecordingLease(
                                creator_id=creator,
                                account_id=dy_account,
                                session_id=bili,
                                owner_id="invalid",
                                fence=1,
                                expires_at=now,
                                heartbeat_at=now,
                            )
                        )
                        await db.flush()
                await configure(db, owner, AfterLive(session_id=douyin, action="deactivate"))
                other.state = "CLOSED"
                other.ended_at = now
                assert not await apply_after_live(db, owner, other_account, other)
                assert owner.active
                assert await pending(db, creator)
                await db.flush()
                first.state = "CLOSED"
                first.ended_at = now
                assert await apply_after_live(db, owner, first_account, first)
                assert not (await detail(db, creator)).active
                assert not await pending(db, creator)
        finally:
            await database.dispose()

    asyncio.run(exercise())
