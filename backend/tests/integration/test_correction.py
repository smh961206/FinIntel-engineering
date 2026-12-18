"""临时 PG17 中验证离线校对发布及跨 worker ASR 准入。"""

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
    DomainEvent,
    Outbox,
    SourceAnchor,
    TranscriptSegment,
    VersionCitation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import ClaimedAttempt, ClaimRejected, TaskDraft, TaskRuntime
from finintel.runtime.worker import ExecutionContext, LeaseGuard
from finintel.transcription.correction import Correction, correction_draft

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("M004_APP_ASYNC_DSN"), reason="未配置临时 PG17"),
]


def test_correct_and_preserve_manual() -> None:
    asyncio.run(_correct())


async def _correct() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, _ = await create_live(database)
        doc, raw, line, anchor = [uuid4() for _ in range(4)]
        async with database.session_factory.begin() as db:
            document = Document(id=doc, kind="raw_asr", content_id=content)
            db.add(document)
            await db.flush()
            db.add(
                DocumentVersion(
                    id=raw,
                    document_id=doc,
                    revision=1,
                    origin="source",
                    body="涨幅3%",
                    schema_version="raw_asr.v1",
                    input_hash="0" * 64,
                )
            )
            await db.flush()
            document.current_version_id = raw
            db.add(
                TranscriptSegment(
                    id=line,
                    raw_document_id=doc,
                    content_id=content,
                    part_no=1,
                    sequence_no=0,
                    start_ms=0,
                    end_ms=1200,
                    precision="SEGMENT",
                )
            )
            db.add(
                SourceAnchor(
                    id=anchor,
                    source_version_id=raw,
                    part_no=1,
                    start_ms=0,
                    end_ms=1200,
                    precision="SEGMENT",
                    quote_text="涨幅3%",
                )
            )
        worker, _ = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        output = {
            "segments": [
                {
                    "segment_ref": str(line),
                    "corrected_text": "涨幅3%。",
                    "uncertain_terms": [],
                    "edits": [
                        {
                            "start": 3,
                            "end": 4,
                            "original": "%",
                            "replacement": "%。",
                            "reason": "句末标点",
                            "kind": "punctuation",
                        }
                    ],
                }
            ]
        }
        spec = Correction(
            segment_id=line, raw_version_id=raw, anchor_id=anchor, task_code="PT-001", output=output
        )
        draft = correction_draft(content, spec)
        runtime = worker.runtime
        task = (await runtime.create_task(draft)).task
        assert (await runtime.create_task(draft)).task.id == task.id
        assert (
            await worker.task_worker.execute(
                task_id=task.id, dispatch_generation=1, worker_id="test"
            )
            == "completed:SUCCESS"
        )
        key = UUID((await runtime.get_task(task.id)).task.result_manifest["result_version_ids"][0])
        async with database.session() as db:
            version = await db.get(DocumentVersion, key)
            assert version
            assert version.body == "涨幅3%。"
            assert version.agent_run_id
            assert (
                await db.scalar(
                    select(VersionCitation.anchor_id).where(VersionCitation.version_id == key)
                )
                == anchor
            )
            assert (
                await db.scalar(select(DomainEvent.topic).where(DomainEvent.object_id == line))
                == "transcript.segment.corrected"
            )
            corrected_doc = version.document_id
        next_spec = spec.model_copy(update={"base_version_id": key, "task_code": "PT-002"})
        next_task = (await runtime.create_task(correction_draft(content, next_spec))).task
        claim = await runtime.claim(task_id=next_task.id, dispatch_generation=1, worker_id="test")
        assert isinstance(claim, ClaimedAttempt)
        guard = LeaseGuard(runtime, claim, heartbeat_seconds=1, lease_seconds=30)
        outcome = await worker.task_worker.handlers["live_correct"].execute(
            ExecutionContext(claim, next_task.kind, claim.input_manifest, guard, runtime)
        )
        manual = uuid4()
        async with database.session_factory.begin() as db:
            target = await db.get(Document, corrected_doc)
            assert target
            db.add(
                DocumentVersion(
                    id=manual,
                    document_id=corrected_doc,
                    origin="human",
                    revision=2,
                    parent_version_id=key,
                    body="涨幅 3%",
                    schema_version="human.v1",
                    input_hash="1" * 64,
                )
            )
            await db.flush()
            target.current_version_id = manual
        with pytest.raises(ValueError, match="校对版本已变化"):
            await runtime.complete_attempt(
                claim, outcome_state=outcome.state, result_manifest={}, publish=outcome.publish
            )
        await runtime.fail_attempt(
            claim, code="STALE", reason="旧版本", retryable=False, side_effect_state="none"
        )
        async with database.session() as db:
            assert (
                await db.scalar(
                    select(Document.current_version_id).where(Document.id == corrected_doc)
                )
                == manual
            )
            assert (
                await db.scalar(select(DocumentVersion.body).where(DocumentVersion.id == raw))
                == "涨幅3%"
            )
    finally:
        await database.dispose()


def test_asr_capacity() -> None:
    asyncio.run(_capacity())


async def _capacity() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        config = load_runtime_config(ROOT)
        queues = config.queues
        limits = queues.limits.model_copy(update={"asr_per_session": 1})
        definitions = {
            **queues.queues,
            "realtime_asr": queues.queues["realtime_asr"].model_copy(update={"concurrency": 2}),
        }
        config = config.model_copy(
            update={"queues": queues.model_copy(update={"limits": limits, "queues": definitions})}
        )
        runtime = TaskRuntime(database, limits=limits, config=config)

        async def create(content: UUID) -> UUID:
            draft = TaskDraft(
                kind="live_segment.asr",
                queue="realtime_asr",
                handler="live_asr",
                workflow_key="live_segment",
                workflow_version="0.5",
                scope_key=str(uuid4()),
                node_id="asr",
                semantic_inputs={},
                config_signature="test",
                content_id=content,
            )
            return (await runtime.create_task(draft)).task.id

        async def claim(key: UUID, generation: int = 1) -> ClaimedAttempt | ClaimRejected:
            return await runtime.claim(
                task_id=key, dispatch_generation=generation, worker_id=str(uuid4())
            )

        async def release(claimed: ClaimedAttempt) -> None:
            await runtime.fail_attempt(
                claimed,
                code="END_TEST",
                reason="结束测试",
                retryable=False,
                side_effect_state="none",
            )

        _, content, _ = await create_live(database)
        a, b = await create(content), await create(content)
        pair = await asyncio.gather(claim(a), claim(b))
        assert pair.count(ClaimRejected("asr_capacity")) == 1
        active = next(item for item in pair if isinstance(item, ClaimedAttempt))
        waiting = b if active.task_id == a else a
        view = await runtime.get_task(waiting)
        assert view.task.dispatch_generation == 2
        assert view.attempt_no == 0
        async with database.session_factory.begin() as db:
            wake = await db.scalar(
                select(Outbox).where(
                    Outbox.payload["task_id"].astext == str(waiting),
                    Outbox.payload["dispatch_generation"].astext == "2",
                )
            )
            assert wake
            assert wake.available_at > wake.created_at
            wake.available_at = datetime.now(UTC)
        second = await claim(await create((await create_live(database))[1]))
        assert isinstance(second, ClaimedAttempt)
        third = await create((await create_live(database))[1])
        assert await claim(third) == ClaimRejected("asr_capacity")
        await release(active)
        resumed = await claim(waiting, 2)
        assert isinstance(resumed, ClaimedAttempt)
        assert resumed.attempt_no == 1
        await release(resumed)
        await release(second)
        final = await claim(third, 2)
        assert isinstance(final, ClaimedAttempt)
        await release(final)
    finally:
        await database.dispose()
