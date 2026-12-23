"""显式回放样本，临时 PG17 任务、实体与校对。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import (
    Document,
    DocumentVersion,
    FinancialEntity,
    LiveSession,
    RecordingRun,
    SourceAnchor,
    Task,
    TimelineEntry,
    TranscriptSegment,
    VersionCitation,
    VersionEntity,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_maintenance import live_maintenance
from finintel.runtime.config import load_runtime_config
from finintel.timeline import Batch, freeze_inputs
from finintel.timeline.live_window import next_window
from finintel.timeline.trigger import changed_anchors, scan_revisions

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("M004_APP_ASYNC_DSN"), reason="未配置临时 PG17"),
]


def test_trigger(tmp_path: Path) -> None:
    asyncio.run(_trigger(tmp_path))


async def _trigger(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session = await create_live(database)
        worker, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        runtime = worker.runtime
        doc, raw, anchor, corrected, revision, entity = [uuid4() for _ in range(6)]
        entry = {
            "heading": "校对测试",
            "summary": "原文",
            "anchor_refs": [str(anchor)],
            "state": "open",
        }
        batch = Batch(
            session_id=session,
            fence=1,
            anchor_ids=(anchor,),
            delta={
                "base_version_ref": None,
                "continuity_notes": [],
                "operations": [{"op": "APPEND", "local_key": "a", "entry": entry}],
            },
        )
        async with database.session_factory.begin() as db:
            source = Document(id=doc, kind="raw_asr", content_id=content)
            line = TranscriptSegment(
                content_id=content,
                raw_document_id=doc,
                sequence_no=0,
                start_ms=0,
                end_ms=30000,
                part_no=1,
                precision="SEGMENT",
            )
            for row in (
                RecordingRun(
                    session_id=session,
                    run_no=1,
                    fence=1,
                    state="STOPPED",
                    started_at=datetime.now(UTC),
                ),
                source,
                DocumentVersion(
                    id=raw,
                    document_id=doc,
                    revision=1,
                    origin="source",
                    body="原文",
                    schema_version="1",
                    input_hash="1" * 64,
                ),
                SourceAnchor(
                    id=anchor,
                    source_version_id=raw,
                    part_no=1,
                    start_ms=0,
                    end_ms=30000,
                    precision="SEGMENT",
                    quote_text="原文",
                ),
                line,
            ):
                db.add(row)
                await db.flush()
            source.current_version_id = raw
            live = await db.get(LiveSession, session)
            assert live
            live.state = "FINALIZING"
            await db.flush()
            window = await next_window(db, session)
            assert window is not None
            initial = window.replay(batch.delta)
        assert not await scan_revisions(runtime, (initial,))
        assert not await scan_revisions(
            runtime, (initial.model_copy(update={"fence": 2}),), include_new=True
        )
        foreign = initial.model_copy(
            update={
                "delta": {
                    **batch.delta,
                    "operations": [
                        {
                            "op": "APPEND",
                            "local_key": "a",
                            "entry": {**entry, "anchor_refs": [str(uuid4())]},
                        }
                    ],
                }
            }
        )
        assert not await scan_revisions(runtime, (foreign,), include_new=True)
        (first_id,) = await scan_revisions(runtime, (initial,), include_new=True)
        assert await scan_revisions(runtime, (initial,), include_new=True) == (first_id,)
        assert (
            await worker.task_worker.execute(
                task_id=first_id, dispatch_generation=1, worker_id="test"
            )
            == "completed:SUCCESS"
        )
        assert not await scan_revisions(runtime, (initial,), include_new=True)
        base = UUID(
            (await runtime.get_task(first_id)).task.result_manifest["result_version_ids"][0]
        )
        async with database.session_factory.begin() as db:
            saved_line = await db.get(TranscriptSegment, line.id)
            assert saved_line is not None
            key = await db.scalar(
                select(TimelineEntry.entry_key).where(TimelineEntry.timeline_version_id == base)
            )
            assert key
            assert not await changed_anchors(db, content)
            target = Document(id=corrected, kind="transcript", content_id=content)
            for item in (
                target,
                DocumentVersion(
                    id=revision,
                    document_id=corrected,
                    revision=1,
                    origin="human",
                    body="原文。",
                    schema_version="1",
                    input_hash="2" * 64,
                ),
                VersionInput(version_id=revision, input_version_id=raw, role="raw_asr"),
                VersionCitation(version_id=revision, anchor_id=anchor, position=0),
            ):
                db.add(item)
                await db.flush()
            target.current_version_id = revision
            saved_line.corrected_document_id = corrected
            await db.flush()
            assert await changed_anchors(db, content) == (anchor,)

        def update(head: UUID, summary: str) -> Batch:
            return batch.model_copy(
                update={
                    "delta": {
                        "base_version_ref": str(head),
                        "continuity_notes": [],
                        "operations": [
                            {
                                "op": "UPDATE",
                                "entry_ref": str(key),
                                "entry": {**entry, "summary": summary},
                            }
                        ],
                    }
                }
            )

        async with database.session() as db:
            sample = await freeze_inputs(db, content, update(base, "原文。"))
        stale = sample.model_copy(update={"fence": 2})
        assert not await scan_revisions(runtime, (stale, update(base, "旧输入")))
        async with live_maintenance(
            runtime,
            stack.providers,
            root,
            samples=(stale, sample.model_copy(update={"delta": {}}), sample),
        ):
            async with asyncio.timeout(10):
                while True:
                    async with database.session() as db:
                        task_id = await db.scalar(
                            select(Task.id).where(Task.content_id == content, Task.id != first_id)
                        )
                    if task_id:
                        break
                    await asyncio.sleep(0.05)
        assert await scan_revisions(runtime, (sample,)) == (task_id,)
        assert (
            await worker.task_worker.execute(
                task_id=task_id, dispatch_generation=1, worker_id="test"
            )
            == "completed:SUCCESS"
        )
        assert not await scan_revisions(runtime, (sample,))
        head = UUID((await runtime.get_task(task_id)).task.result_manifest["result_version_ids"][0])
        async with database.session_factory.begin() as db:
            assert not await changed_anchors(db, content)
            db.add(
                FinancialEntity(
                    id=entity,
                    kind="company",
                    namespace="fixture",
                    external_key=str(entity),
                    name="样本公司",
                )
            )
            await db.flush()
            db.add(VersionEntity(version_id=revision, entity_id=entity, role="mention"))
            await db.flush()
            assert await changed_anchors(db, content) == (anchor,)
            latest = await freeze_inputs(db, content, update(head, "更新实体"))
        assert latest.entity_hash
        assert not await scan_revisions(
            runtime, (update(head, "旧输入").model_copy(update={"corrected": sample.corrected}),)
        )
        first, second = await asyncio.gather(
            scan_revisions(runtime, (latest,)), scan_revisions(runtime, (latest,))
        )
        assert first == second
        assert first[0] != task_id
        assert (
            await worker.task_worker.execute(
                task_id=first[0], dispatch_generation=1, worker_id="test"
            )
            == "completed:SUCCESS"
        )
        async with database.session() as db:
            assert not await changed_anchors(db, content)
    finally:
        await database.dispose()
