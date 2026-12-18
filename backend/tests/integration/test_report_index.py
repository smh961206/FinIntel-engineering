"""临时 PG17 检查部分报告文本与证据绑定、版本切换和迟到发布。"""

import asyncio
import os
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select
from test_coverage_db import seed_ended

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import DomainEvent, RecordingGap, SearchChunk, Task, VersionCitation
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.runtime.config import load_runtime_config
from finintel.timeline.partial_report import enqueue_partial_report
from finintel.timeline.report_index import KIND, REVISION, index_page

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_report_index() -> None:
    asyncio.run(_verify())


async def _verify() -> None:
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
                task_id=task.id, dispatch_generation=1, worker_id="index-test"
            )

        async def publish() -> Task:
            report = (await enqueue_partial_report(runtime, session)).task
            assert await execute(report) == "completed:PARTIAL_SUCCESS"
            version = (await runtime.get_task(report.id)).task.result_manifest[
                "result_version_ids"
            ][0]

            async def sweep() -> None:
                cursor = None
                while True:
                    cursor = await index_page(runtime, after=cursor, limit=2)
                    if not cursor:
                        return

            await asyncio.gather(sweep(), sweep())
            async with database.session() as db:
                return (
                    await db.scalars(
                        select(Task).where(
                            Task.kind == KIND,
                            Task.content_id == report.content_id,
                            Task.input_manifest["semantic_inputs"]["version_id"].as_string()
                            == version,
                        )
                    )
                ).one()

        async def gap(start: int) -> None:
            async with database.session_factory.begin() as db:
                db.add(
                    RecordingGap(
                        session_id=session,
                        start_ms=start,
                        end_ms=start + 1000,
                        reason="DISCONNECT",
                        precision="SEGMENT",
                    )
                )

        first = await publish()
        assert await execute(first) == "completed:SUCCESS"
        assert (await execute(first)).startswith("noop:")
        await gap(3000)
        stale = await publish()
        await gap(4000)
        latest = await publish()
        assert await execute(stale) == "failed:INVALID_REPORT_INDEX"
        assert await execute(latest) == "completed:SUCCESS"
        async with database.session() as db:
            for task in (first, latest):
                key = UUID(task.input_manifest["semantic_inputs"]["version_id"])
                chunk = (
                    await db.scalars(
                        select(SearchChunk).where(
                            SearchChunk.version_id == key,
                            SearchChunk.index_revision == REVISION,
                            SearchChunk.search_vector.op("@@")(
                                func.plainto_tsquery("simple", "原文")
                            ),
                        )
                    )
                ).one()
                assert chunk.anchor_id
                assert chunk.anchor_id == await db.scalar(
                    select(VersionCitation.anchor_id).where(VersionCitation.version_id == key)
                )
                assert (
                    await db.scalars(
                        select(DomainEvent.event_id).where(
                            DomainEvent.topic == "index.updated",
                            DomainEvent.payload["version_id"].as_string() == str(key),
                        )
                    )
                ).one()
            old_key = UUID(stale.input_manifest["semantic_inputs"]["version_id"])
            assert not await db.scalar(
                select(SearchChunk.id).where(SearchChunk.version_id == old_key)
            )
    finally:
        await database.dispose()
