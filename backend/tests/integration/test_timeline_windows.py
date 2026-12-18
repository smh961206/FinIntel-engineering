"""跨页修订必须在每一轮重新冻结输入。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import (
    Document,
    DocumentVersion,
    FinancialEntity,
    RecordingRun,
    SourceAnchor,
    TimelineEntry,
    TranscriptSegment,
    VersionEntity,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.runtime.config import load_runtime_config
from finintel.timeline import Batch, freeze_inputs
from finintel.timeline.persistence import publish
from finintel.timeline.trigger import RevisionWindow, revision_windows, scan_revisions

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def _entry(key: UUID, summary: str) -> dict[str, object]:
    return {"state": "open", "heading": "样本主题", "summary": summary, "anchor_refs": [str(key)]}


async def _seed(db: AsyncSession, content: UUID, session: UUID) -> UUID:
    db.add(
        RecordingRun(
            session_id=session, run_no=1, fence=1, state="STOPPED", started_at=datetime.now(UTC)
        )
    )
    anchors = tuple(uuid4() for _ in range(6))
    entity = uuid4()
    db.add(
        FinancialEntity(
            id=entity,
            kind="company",
            namespace="fixture",
            external_key=str(entity),
            name="样本公司",
        )
    )
    sources = []
    for i, anchor in enumerate(anchors):
        doc = Document(id=uuid4(), kind="raw_asr", content_id=content)
        db.add(doc)
        await db.flush()
        raw = uuid4()
        sources.append(raw)
        db.add(
            DocumentVersion(
                id=raw,
                document_id=doc.id,
                revision=1,
                origin="source",
                body="原文",
                schema_version="1",
                input_hash=str(i) * 64,
            )
        )
        await db.flush()
        doc.current_version_id = raw
        db.add(
            SourceAnchor(
                id=anchor,
                source_version_id=raw,
                part_no=1,
                start_ms=i * 1000,
                end_ms=(i + 1) * 1000,
                precision="SEGMENT",
                quote_text="原文",
            )
        )
        db.add(
            TranscriptSegment(
                content_id=content,
                raw_document_id=doc.id,
                sequence_no=i,
                start_ms=i * 1000,
                end_ms=(i + 1) * 1000,
                part_no=1,
                precision="SEGMENT",
            )
        )
    await db.flush()
    batch = Batch(
        session_id=session,
        fence=1,
        anchor_ids=anchors,
        delta={
            "base_version_ref": None,
            "continuity_notes": [],
            "operations": [
                {"op": "APPEND", "local_key": f"a{i}", "entry": _entry(a, "原文")}
                for i, a in enumerate(anchors)
            ],
        },
    )
    base = await publish(db, batch, content)
    for raw in sources:
        db.add(VersionEntity(version_id=raw, entity_id=entity, role="mention"))
    await db.flush()
    return base


async def _sample(db: AsyncSession, content: UUID, session: UUID, window: RevisionWindow) -> Batch:
    ops = [
        {"op": "UPDATE", "entry_ref": str(k), "entry": _entry(a, "更新实体")}
        for k, a in zip(window.entry_keys, window.anchor_ids, strict=True)
    ]
    return await freeze_inputs(
        db,
        content,
        Batch(
            session_id=session,
            fence=1,
            anchor_ids=window.anchor_ids,
            delta={
                "base_version_ref": str(window.base_version_id),
                "continuity_notes": [],
                "operations": ops,
            },
        ),
    )


def _legacy_payload(session: Session, _context: object, _instances: object) -> None:
    # 仅在测试初版 INSERT 之前构造旧格式，不更新任何已发布版本。
    for row in session.new:
        if isinstance(row, DocumentVersion) and row.schema_version == "timeline-offline-v1":
            row.payload.pop("anchor_entity_hashes")


@pytest.mark.parametrize("legacy", [False, True])
def test_windows(legacy: bool) -> None:
    asyncio.run(_verify(legacy))


async def _verify(legacy: bool) -> None:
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
        async with database.session_factory.begin() as db:
            if legacy:
                event.listen(db.sync_session, "before_flush", _legacy_payload)
            base = await _seed(db, content, session)
            original = base
            if legacy:
                event.remove(db.sync_session, "before_flush", _legacy_payload)
                assert not await revision_windows(db, content)
            first, last = await revision_windows(db, content, include_missing=legacy)
            assert len(first.entry_keys) == 5
            assert len(last.entry_keys) == 1
            stale = await _sample(db, content, session, last)
            if legacy:
                stale = stale.model_copy(update={"rebuild_entities": True})
        for window in (first, last):
            async with database.session() as db:
                current = (await revision_windows(db, content, include_missing=legacy))[0]
                assert current.base_version_id == base
                assert current.entry_keys == window.entry_keys
                sample = await _sample(db, content, session, current)
            if legacy:
                assert not await scan_revisions(runtime, (sample,))
                sample = sample.model_copy(update={"rebuild_entities": True})
            (task,) = await scan_revisions(runtime, (sample,))
            with patch.object(stack.runtime, "run", wraps=stack.runtime.run) as run:
                assert (
                    await worker.task_worker.execute(
                        task_id=task, dispatch_generation=1, worker_id="windows"
                    )
                    == "completed:SUCCESS"
                )
                assert run.await_args
                prompt = run.await_args.args[0].envelope.payload
                assert set(map(str, window.entry_keys)) <= {
                    r["entry_ref"] for r in prompt["current_entries"]
                }
                assert len(prompt["current_entries"]) == 5
            assert not await scan_revisions(runtime, (stale,))
            head = UUID(
                (await runtime.get_task(task)).task.result_manifest["result_version_ids"][0]
            )
            async with database.session() as db:
                version = await db.get(DocumentVersion, head)
                assert version
                assert version.parent_version_id == base
                if legacy:
                    assert version.payload["rebuilt_entity_anchors"] == sorted(
                        map(str, window.anchor_ids)
                    )
            base = head
        async with database.session() as db:
            assert not await revision_windows(db, content, include_missing=True)
            if legacy:
                prior = await db.get(DocumentVersion, original)
                assert prior
                assert "anchor_entity_hashes" not in prior.payload
            summaries = await db.scalars(
                select(TimelineEntry.summary).where(TimelineEntry.timeline_version_id == base)
            )
            assert list(summaries) == ["更新实体"] * 6
    finally:
        await database.dispose()
