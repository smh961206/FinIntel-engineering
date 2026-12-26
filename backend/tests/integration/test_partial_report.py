"""临时 PG17 上验证已确认下播后的部分报告和历史保护。"""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_coverage_db import seed_ended

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.budget import BudgetLimits
from finintel.db.models import (
    Document,
    DocumentVersion,
    DomainEvent,
    LiveSession,
    RecordingGap,
    RecordingRun,
    Report,
    Task,
    VersionCitation,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskView
from finintel.timeline.partial_report import enqueue_partial_report

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("scenario", ["publish", "stale", "blocked", "late_layout"])
def test_partial_report(scenario: str) -> None:
    asyncio.run(_report(scenario))


async def _report(scenario: str) -> None:
    blocked = scenario == "blocked"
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

        async def execute(view: TaskView) -> str:
            return await app.task_worker.execute(
                task_id=view.task.id,
                dispatch_generation=view.task.dispatch_generation,
                worker_id="report-test",
            )

        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            assert live
            live.ended_at = datetime.now(UTC)
            run = await db.scalar(select(RecordingRun).where(RecordingRun.session_id == session))
            assert run
            run.ended_at = live.ended_at
            run.process_info = {**run.process_info, "deferred_archive": True}
        with pytest.raises(ValueError, match="尾片仍待独立封存"):
            await enqueue_partial_report(runtime, session)
        async with database.session_factory.begin() as db:
            run = await db.scalar(select(RecordingRun).where(RecordingRun.session_id == session))
            assert run
            run.process_info = {
                k: v for k, v in run.process_info.items() if k != "deferred_archive"
            }
        first, same = await asyncio.gather(
            enqueue_partial_report(runtime, session), enqueue_partial_report(runtime, session)
        )
        assert first.task.id == same.task.id
        if scenario == "stale":
            complete = runtime.complete_attempt

            async def late_gap(*args: Any, **kwargs: Any) -> TaskView:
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
                return await complete(*args, **kwargs)

            with patch.object(runtime, "complete_attempt", side_effect=late_gap):
                assert await execute(first) == "failed:publication_failed"
            async with database.session() as db:
                assert not await db.scalar(
                    select(Report).where(Report.content_id == first.task.content_id)
                )
            assert (await enqueue_partial_report(runtime, session)).task.id != first.task.id
            return
        if scenario == "late_layout":
            layout_id = uuid4()
            async with database.session_factory.begin() as db:
                db.add(
                    Task(
                        id=layout_id,
                        kind="transcript.reading_layout",
                        content_id=first.task.content_id,
                        state="QUEUED",
                        idempotency_key=str(uuid4()),
                    )
                )
            with pytest.raises(ValueError, match="在途"):
                await enqueue_partial_report(runtime, session)
        status = await execute(first)
        if scenario == "late_layout":
            async with database.session_factory.begin() as db:
                layout = await db.get(Task, layout_id)
                assert layout
                layout.state = "SUCCESS"
        published = (await runtime.get_task(first.task.id)).task
        query = select(Report).where(Report.content_id == first.task.content_id)
        if blocked:
            assert published.state == "WAITING_BUDGET", status
            async with database.session() as db:
                assert not await db.scalar(query)
            return
        assert status == "completed:PARTIAL_SUCCESS"
        assert (await enqueue_partial_report(runtime, session)).task.id == first.task.id
        key = UUID(published.result_manifest["result_version_ids"][0])
        async with database.session_factory.begin() as db:
            report = (await db.scalars(query)).one()
            version = await db.get(DocumentVersion, key)
            assert version
            assert version.document_id == report.document_id
            assert version.payload["partial"]
            assert version.payload["coverage"]["transcribed_bps"] == 3333
            assert "样本原文" in version.body
            assert "33.33%" in version.body
            assert "1000 毫秒至3000 毫秒 · 未转录" in version.body
            assert "尚未校对" in version.body
            assert await db.scalar(
                select(VersionCitation.anchor_id).where(VersionCitation.version_id == key)
            )
            assert await db.scalar(
                select(VersionInput.input_version_id).where(VersionInput.version_id == key)
            )
            assert await db.scalar(
                select(DomainEvent.event_id).where(
                    DomainEvent.topic == "report.updated",
                    DomainEvent.object_id == report.document_id,
                )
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
        next_task = await enqueue_partial_report(runtime, session)
        assert next_task.task.id != first.task.id
        assert await execute(next_task) == "completed:PARTIAL_SUCCESS"
        async with database.session_factory.begin() as db:
            doc = await db.get(Document, report.document_id)
            assert doc
            current = await db.get(DocumentVersion, doc.current_version_id)
            assert current
            assert current.parent_version_id == key
            assert current.payload["coverage"]["duration_ms"] == 4000
            human = DocumentVersion(
                document_id=doc.id,
                revision=3,
                parent_version_id=current.id,
                origin="human",
                schema_version=current.schema_version,
                input_hash="a" * 64,
                body="人工修改",
            )
            db.add(human)
            await db.flush()
            doc.current_version_id = human.id
        with pytest.raises(ValueError, match="人工"):
            await enqueue_partial_report(runtime, session)
    finally:
        await database.dispose()
