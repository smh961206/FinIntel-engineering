"""真实 FFmpeg 清单落盘后，模拟摘要登记或写入终态前中断。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_live_pipeline import synthetic

from finintel.db.models import MediaSegment, RecordingLease, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.lease import PgLeaseStore, Ticket
from finintel.recording.reconcile import reconcile_page
from finintel.recording.rolling import RollingPolicy
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


class InterruptedStore(PgLeaseStore):
    prefix_only: bool = False

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        if terminal == "RECONNECT_WAIT" or (self.prefix_only and "pending_final_sha256" in info):
            raise OSError("终态写入前中断")
        await super().update(ticket, info, terminal=terminal)


def test_short_unregistered_manifest(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path, synthetic(8), prefix_only=True, short=True))


@pytest.mark.parametrize("prefix_only", [True, False])
def test_tail(tmp_path: Path, prefix_only: bool) -> None:
    asyncio.run(_verify(tmp_path, synthetic(80 if prefix_only else 8), prefix_only))


async def _verify(root: Path, source: bytes, prefix_only: bool, *, short: bool = False) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        store = InterruptedStore(database)
        store.prefix_only = prefix_only
        supervisor = RecorderSupervisor(
            root, store, rolling=RollingPolicy(readrate=16 if prefix_only and not short else 0)
        )
        with pytest.raises(OSError, match="终态写入"):
            await supervisor.capture(
                Session(session, datetime.now(UTC)), creator, source, start_ms=0
            )
        async with database.session_factory.begin() as db:
            lease = (
                await db.scalars(select(RecordingLease).where(RecordingLease.creator_id == creator))
            ).one()
            lease.expires_at = datetime.now(UTC) - timedelta(seconds=5)
            run = (
                await db.scalars(select(RecordingRun).where(RecordingRun.session_id == session))
            ).one()
            assert ("pending_final_sha256" in run.process_info) != prefix_only
            if prefix_only and not short:
                assert len(run.process_info["sealed_videos"]) == 1
        folder = root / run.id.hex
        video = folder / "video-000000.mkv"
        query = select(MediaSegment).where(MediaSegment.run_id == run.id)
        if short:
            manifest = folder / "manifest.json"
            original_manifest = manifest.read_bytes()
            original_video = video.read_bytes()
            assert original_manifest
            assert original_video
            await reconcile_page(database, root)
            await reconcile_page(database, root)
            async with database.session() as db:
                assert not await db.scalar(query)
                saved = await db.get(RecordingRun, run.id)
                assert saved
                assert saved.state == "FAILED"
                assert saved.ended_at
                assert saved.process_info["tail_unverified"] is True
                assert saved.process_info["recovered_videos"] == 0
                assert "last_end_ms" not in saved.process_info
                assert "manifest_sha256" not in saved.process_info
            assert manifest.read_bytes() == original_manifest
            assert video.read_bytes() == original_video
            return
        original = video.read_bytes()
        video.write_bytes(b"X" + original[1:])
        await reconcile_page(database, root)
        async with database.session() as db:
            assert not await db.scalar(query)
        video.write_bytes(original)
        await asyncio.gather(reconcile_page(database, root), reconcile_page(database, root))
        await reconcile_page(database, root)
        async with database.session() as db:
            segment = (await db.scalars(query)).one()
            assert segment.track == "video"
            saved = await db.get(RecordingRun, run.id)
            assert saved
            assert saved.state == ("INTERRUPTED" if prefix_only else "RECONNECT_WAIT")
            assert saved.process_info["last_end_ms"] == segment.end_ms
            assert saved.process_info["tail_unverified"] == prefix_only
            assert saved.process_info["audio_batches"] == (2 if prefix_only else 1)
        assert video.read_bytes() == original
    finally:
        await database.dispose()
