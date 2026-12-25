"""下播扫描只认数据库事实。与其他测试共享临时库，断言仅限本场任务。"""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select
from test_coverage_db import seed_ended

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.budget import BudgetLimits
from finintel.db.models import LiveSession, RecordingGap, RecordingRun, Report, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.runtime.config import load_runtime_config
from finintel.timeline.partial_report import KIND
from finintel.timeline.schedule import schedule_page

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("blocked", [False, True])
def test_schedule(blocked: bool) -> None:
    asyncio.run(_verify(blocked))


async def _verify(blocked: bool) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(database)
        app, _ = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=BudgetLimits(Decimal(0), Decimal(0), "CNY")
            if blocked
            else FAKE_BUDGET_LIMITS,
        )
        runtime = app.runtime

        async def sweep() -> None:
            cursor: UUID | None = None
            while True:
                new = await schedule_page(runtime, after=cursor, limit=1)
                if not new:
                    return
                assert not cursor or new > cursor
                cursor = new

        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            assert live
            content = live.content_id
            run = (
                await db.scalars(select(RecordingRun).where(RecordingRun.session_id == session))
            ).one()
            live.ended_at = run.ended_at = datetime.now(UTC)
            run.process_info = {
                **run.process_info,
                "audio_batches": 1,
                "audio_dispatch_complete": True,
                "manifest_sha256": "a" * 64,
                "audio_dispatch_sha256": "b" * 64,
            }
            run_id = run.id

        async def tasks() -> list[Task]:
            async with database.session() as db:
                return list(
                    await db.scalars(
                        select(Task).where(Task.content_id == content, Task.kind == KIND)
                    )
                )

        with pytest.raises(ValueError, match="批次"):
            await schedule_page(runtime, limit=0)
        await sweep()
        assert not await tasks()
        async with database.session_factory.begin() as db:
            row = await db.get(RecordingRun, run_id)
            assert row
            row.process_info = {**row.process_info, "audio_dispatch_sha256": "a" * 64}
            live = await db.get(LiveSession, session)
            assert live
            live.platform_state = "UNKNOWN"
        await sweep()
        assert not await tasks()
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            assert live
            live.platform_state = "OFFLINE"
        await asyncio.gather(sweep(), sweep())
        (first,) = await tasks()
        status = await app.task_worker.execute(
            task_id=first.id, dispatch_generation=1, worker_id="schedule"
        )
        assert status == ("deferred:WAITING_BUDGET" if blocked else "completed:PARTIAL_SUCCESS")
        await sweep()
        assert [task.id for task in await tasks()] == [first.id]
        async with database.session_factory.begin() as db:
            db.add(
                RecordingGap(
                    session_id=session,
                    start_ms=3000,
                    end_ms=4000,
                    reason="DISCONNECT",
                    precision="SEGMENT",
                )
            )
        await asyncio.gather(sweep(), sweep())
        if blocked:
            assert [task.id for task in await tasks()] == [first.id]
            async with database.session() as db:
                assert not await db.scalar(select(Report.id).where(Report.content_id == content))
        else:
            (second,) = [task for task in await tasks() if task.id != first.id]
            assert (
                second.input_manifest["semantic_inputs"]["base"]
                == (await runtime.get_task(first.id)).task.result_manifest["result_version_ids"][0]
            )
            assert (
                await app.task_worker.execute(
                    task_id=second.id, dispatch_generation=1, worker_id="schedule"
                )
                == "completed:PARTIAL_SUCCESS"
            )
            await sweep()
            assert len(await tasks()) == 2
    finally:
        await database.dispose()
