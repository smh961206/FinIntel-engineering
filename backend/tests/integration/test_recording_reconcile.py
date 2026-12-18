"""临时 PG 模拟监管器丢失，测试进程持真实文件锁模拟子进程存活。"""

import asyncio
import os
from datetime import timedelta
from pathlib import Path

import pytest
from live_fixture import create_live
from sqlalchemy import func, select

from finintel.db.models import RecordingLease, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.dispatch import dispatchable
from finintel.recording.lease import LeaseConflict, PgLeaseStore
from finintel.recording.reconcile import reconcile_page
from finintel.recording.rolling import RollingIndex
from finintel.recording.supervisor import _claim

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_expired_recording(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path))


async def _scenario(root: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        store = PgLeaseStore(database)
        with _claim(root, creator) as (_, lock_id):
            info = {"synthetic": True, "lock_id": lock_id, "start_ms": 0}
            ticket = await store.acquire(creator, session, info)
            folder = root / ticket.run_id.hex
            folder.mkdir()
            for i in range(6):
                (folder / f"spool-{i:06d}.ts").write_bytes(b"ts")
            (folder / "spool.csv").write_text(
                "".join(f"spool-{i:06d}.ts,{i * 6},{(i + 1) * 6}\n" for i in range(5))
            )
            prefix = RollingIndex(folder, ticket, 0).checkpoint()
            assert prefix
            await store.update(ticket, prefix)
        assert await reconcile_page(database, root, limit=1) is None
        with _claim(root, creator):
            async with database.session() as db, db.begin():
                lease = (
                    await db.scalars(
                        select(RecordingLease).where(RecordingLease.creator_id == creator)
                    )
                ).one()
                lease.expires_at = (
                    await db.execute(select(func.clock_timestamp()))
                ).scalar_one() - timedelta(seconds=1)
            assert await reconcile_page(database, root, limit=1) == ticket.run_id
        eligible = select(RecordingRun.id).where(RecordingRun.id == ticket.run_id, dispatchable())
        async with database.session() as db:
            assert await db.scalar(eligible) is None
        first = folder / "spool-000000.ts"
        first.write_bytes(b"xx")
        await reconcile_page(database, root)
        with pytest.raises(LeaseConflict, match="对账"):
            await store.recovery_point(creator, session)
        with _claim(root, creator), pytest.raises(LeaseConflict, match="对账"):
            await store.acquire(
                creator, session, {**info, "previous_end_ms": 30000, "start_ms": 30000}
            )
        first.write_bytes(b"ts")
        await reconcile_page(database, root)
        assert await reconcile_page(database, root, limit=1) is None
        assert await store.recovery_point(creator, session) == 30000
        assert (folder / "spool-000005.ts").read_bytes() == b"ts"
        async with database.session() as db:
            assert await db.scalar(eligible) == ticket.run_id
            run = await db.get(RecordingRun, ticket.run_id)
            assert run
            assert run.state == "INTERRUPTED"
            assert run.process_info["tail_unverified"] is True
        with _claim(root, creator):
            resumed = await store.acquire(
                creator, session, {**info, "previous_end_ms": 30000, "start_ms": 30000}
            )
            assert resumed.fence == ticket.fence + 1
            await store.update(resumed, {}, terminal="FAILED")
    finally:
        await database.dispose()
