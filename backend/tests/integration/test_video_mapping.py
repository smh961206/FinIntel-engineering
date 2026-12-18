"""使用真实 FFmpeg 封存片和跨界音频样本验证映射。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_live_pipeline import synthetic

from finintel.db.models import MediaSegment, RecordingGap
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.recording.audio import decode_spools
from finintel.recording.lease import PgLeaseStore
from finintel.recording.mapping import map_audio
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_cross_video_boundary(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path.resolve(), synthetic(70)))


async def _verify(root: Path, source: bytes) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        capture = await RecorderSupervisor(root, PgLeaseStore(database)).capture(
            Session(session, datetime.now(UTC)), creator, source, start_ms=0
        )
        left, right = capture.videos
        boundary = right.start_ms
        assert left.end_ms == boundary
        # 取跨越真实 MKV 分界的两片封存 TS，不根据序号推算起点。
        parts = tuple(p for p in capture.spools if p.start_ms == boundary or p.end_ms == boundary)
        assert len(parts) == 2
        audio = await decode_spools(
            capture.run_id,
            0,
            parts[0].start_ms,
            tuple(p.path.read_bytes() for p in parts),
            tail=True,
        )
        artifact = await seal_audio(database, root, audio)
        async with database.session() as db:
            segment = (
                await db.scalars(
                    select(MediaSegment.id).where(MediaSegment.artifact_id == artifact)
                )
            ).one()
            mapped = await map_audio(db, session, segment)
            assert mapped.status == "MAPPED"
            first, second = mapped.items
            assert (first.start_ms, first.end_ms) == (audio.start_ms, boundary)
            assert (second.start_ms, second.end_ms) == (boundary, audio.end_ms)
            assert first.offset_ms == audio.start_ms - left.start_ms
            assert second.offset_ms == 0
        async with database.session_factory.begin() as db:
            db.add(
                RecordingGap(
                    session_id=session,
                    start_ms=boundary - 1,
                    end_ms=boundary + 1,
                    reason="DISCONNECT",
                    precision="SEGMENT",
                )
            )
        async with database.session() as db:
            blocked = await map_audio(db, session, segment)
            assert blocked.status == "GAP"
            assert not blocked.items
    finally:
        await database.dispose()
