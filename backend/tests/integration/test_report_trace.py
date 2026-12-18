"""核对当前合成报告检索的来源与失效条件。"""

import asyncio
import os
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from test_coverage_db import seed_ended

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import Content, MediaArtifact, MediaBlob, RecordingGap, SearchChunk, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.runtime.config import load_runtime_config
from finintel.timeline.partial_report import enqueue_partial_report
from finintel.timeline.report_index import KIND, index_page
from finintel.timeline.report_trace import trace_report

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_trace(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path.resolve()))


async def _verify(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(database)
        app, _ = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        runtime = app.runtime

        async def execute(task: Task) -> str:
            return await app.task_worker.execute(
                task_id=task.id, dispatch_generation=1, worker_id="trace-test"
            )

        report = (await enqueue_partial_report(runtime, session)).task
        assert await execute(report) == "completed:PARTIAL_SUCCESS"
        with pytest.raises(ValueError, match="索引"):
            await trace_report(database, session, "原文")
        cursor = None
        while True:
            cursor = await index_page(runtime, after=cursor)
            if not cursor:
                break
        async with database.session() as db:
            index = (
                await db.scalars(
                    select(Task).where(Task.kind == KIND, Task.content_id == report.content_id)
                )
            ).one()
        assert await execute(index) == "completed:SUCCESS"
        page = await trace_report(database, session, "样本原文", limit=1)
        (hit,) = page.items
        assert (hit.start_ms, hit.end_ms, hit.precision) == (0, 1000, "SEGMENT")
        assert "原文" not in page.model_dump_json()
        assert hit.audio_status == "UNSAFE"
        assert hit.video_mapping.status != "MAPPED"
        async with database.session_factory.begin() as db:
            artifact = await db.get(MediaArtifact, hit.artifact_id)
            assert artifact
            blob = await db.get(MediaBlob, artifact.blob_id)
            assert blob
            relative = f"audio/{blob.sha256[:2]}/{blob.sha256}.wav"
            blob.relative_path = relative
            size = blob.size_bytes

        async def check(expected: str) -> None:
            result = await trace_report(database, session, "样本原文", root=root)
            (current,) = result.items
            assert current.anchor_id == hit.anchor_id
            assert current.audio_status == expected
            assert relative not in result.model_dump_json()

        await check("MISSING")
        path = root / relative
        path.parent.mkdir(parents=True)
        path.write_bytes(bytes(size))
        await check("CORRUPT")
        target = path.with_suffix(".other")
        path.rename(target)
        path.symlink_to(target)
        await check("UNSAFE")
        async with database.session_factory.begin() as db:
            await db.execute(
                update(MediaArtifact)
                .where(MediaArtifact.id == hit.artifact_id)
                .values(expires_at=func.now())
            )
        await check("EXPIRED")
        async with database.session_factory.begin() as db:
            await db.execute(
                update(MediaArtifact).where(MediaArtifact.id == hit.artifact_id).values(pinned=True)
            )
        await check("UNSAFE")
        async with database.session_factory.begin() as db:
            await db.execute(
                update(MediaArtifact)
                .where(MediaArtifact.id == hit.artifact_id)
                .values(pinned=False, released_at=func.now())
            )
        await check("RELEASED")
        assert not (await trace_report(database, session, "转录覆盖率")).items
        with pytest.raises(ValueError, match="查询"):
            await trace_report(database, session, "@@")
        async with database.session_factory.begin() as db:
            await db.execute(
                update(Content)
                .where(Content.id == report.content_id)
                .values(archived_at=func.now())
            )
        with pytest.raises(ValueError, match="报告"):
            await trace_report(database, session, "原文")
        async with database.session_factory.begin() as db:
            await db.execute(
                update(Content).where(Content.id == report.content_id).values(archived_at=None)
            )
            await db.execute(
                update(SearchChunk)
                .where(
                    SearchChunk.version_id == page.version_id, SearchChunk.chunk_no == hit.chunk_no
                )
                .values(anchor_id=None)
            )
        with pytest.raises(ValueError, match="索引"):
            await trace_report(database, session, "原文")
        async with database.session_factory.begin() as db:
            await db.execute(
                update(SearchChunk)
                .where(
                    SearchChunk.version_id == page.version_id, SearchChunk.chunk_no == hit.chunk_no
                )
                .values(anchor_id=hit.anchor_id)
            )
            db.add(
                RecordingGap(
                    session_id=session,
                    start_ms=3000,
                    end_ms=4000,
                    reason="DISCONNECT",
                    precision="SEGMENT",
                )
            )
        with pytest.raises(ValueError, match="快照"):
            await trace_report(database, session, "原文")
    finally:
        await database.dispose()
