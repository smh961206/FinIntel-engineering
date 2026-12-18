"""本地合成 FLV，经过实际 FFmpeg 和 PG 租约，不接触平台。"""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_bili_start import _flv

from finintel.collection.live_control import release_monitor, request_stop
from finintel.collection.rooms import Observation
from finintel.db.models import LiveSession, MediaSegment, PlatformAccount, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.bili import BiliBinding, BiliPoll
from finintel.recording.lease import LeaseConflict, PgLeaseStore, Ticket
from finintel.recording.preflight import ManualStop, _target
from finintel.recording.session import Session
from finintel.recording.supervisor import FeedGuard, RecorderSupervisor, TrialStream

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_manual_stop(tmp_path: Path) -> None:
    asyncio.run(exercise(tmp_path, _flv(12)))


async def exercise(root: Path, source: bytes) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, sid = await create_live(database)
        store = PgLeaseStore(database)
        async with database.session() as db:
            account = (
                await db.scalars(
                    select(PlatformAccount).where(PlatformAccount.creator_id == creator)
                )
            ).one()
        now = datetime.now(UTC)
        poll = BiliPoll(
            now,
            Observation("LIVE", binding="123"),
            binding=BiliBinding(
                account.id, creator, account.external_uid, "123", account.room_binding_revision
            ),
        )
        ticket: Ticket

        async def guard() -> None:
            await _target(database, ticket, poll, feeding=True)

        async def prepare(active: Ticket) -> FeedGuard:
            nonlocal ticket
            ticket = active
            return guard

        async def chunks() -> AsyncIterator[bytes]:
            yield source
            async with database.session_factory.begin() as db:
                assert (await request_stop(db, sid)).state == "STOPPING"
                with pytest.raises(ValueError, match="封存"):
                    await release_monitor(db, creator)
            await store.update(ticket, {"media_started": True})
            with pytest.raises(ManualStop):
                await guard()

        await RecorderSupervisor(root, store).capture(
            Session(sid, now),
            creator,
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        async with database.session_factory.begin() as db:
            assert (await request_stop(db, sid)).state == "STOPPED"
            assert await db.scalar(
                select(MediaSegment.id).where(MediaSegment.run_id == ticket.run_id)
            )
            run = await db.get(RecordingRun, ticket.run_id)
            assert run
            assert run.process_info["manual_stop"]
            assert run.ended_at
            live = await db.get(LiveSession, sid)
            assert live
            assert live.state == "ACTIVE"
            assert live.platform_state == "LIVE"
            current = await db.get(PlatformAccount, account.id)
            assert current
            assert current.live_enabled
        with pytest.raises(LeaseConflict, match="用户已停止"):
            await store.acquire(creator, sid, {"synthetic": False})
        async with database.session_factory.begin() as db:
            await release_monitor(db, creator)
            interrupted = await db.get(LiveSession, sid)
            assert interrupted
            assert interrupted.state == "INTERRUPTED"
    finally:
        await database.dispose()
