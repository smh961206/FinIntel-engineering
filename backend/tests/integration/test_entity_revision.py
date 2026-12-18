"""临时 PG17 验证实体关联发布后仅修订受影响的主题。"""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_asr_persistence import fixture

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import (
    Content,
    DocumentVersion,
    FinancialEntity,
    RecordingRun,
    Task,
    TimelineEntry,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_maintenance import live_maintenance
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.timeline import Batch, freeze_inputs
from finintel.timeline.persistence import publish
from finintel.timeline.trigger import revision_windows, scan_revisions
from finintel.transcription import AudioSegment
from finintel.transcription.correction import Correction
from finintel.transcription.entity import KIND, EntitySample
from finintel.transcription.persistence import enqueue_asr
from finintel.transcription.schedule import CorrectionSample, scan_corrections

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_entity_revision(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path))


async def _verify(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session = await create_live(database)
        run_id = uuid4()
        async with database.session_factory.begin() as db:
            db.add(
                RecordingRun(
                    id=run_id,
                    session_id=session,
                    run_no=1,
                    fence=1,
                    state="RECORDING",
                    started_at=datetime.now(UTC),
                    process_info={"synthetic": True},
                )
            )
        worker, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        runtime = worker.runtime
        sealed = fixture(run_id)
        artifact = await seal_audio(database, root, sealed)
        audio = AudioSegment.from_wav(sealed.wav, run_id=run_id, seq=0, start_ms=0, sample_count=16)
        asr = (
            await enqueue_asr(
                runtime, stack.providers, artifact_id=artifact, audio=audio, sequence_no=0
            )
        ).task

        async def execute(task: Task) -> None:
            assert (
                await worker.task_worker.execute(
                    task_id=task.id, dispatch_generation=1, worker_id="sample"
                )
                == "completed:SUCCESS"
            )

        async def tasks(kind: str) -> list[Task]:
            async with database.session() as db:
                return list(
                    await db.scalars(
                        select(Task).where(Task.content_id == content, Task.kind == kind)
                    )
                )

        await execute(asr)
        result = (await runtime.get_task(asr.id)).task.result_manifest
        spec = Correction(
            segment_id=UUID(result["segment_id"]),
            raw_version_id=UUID(result["raw_version_id"]),
            anchor_id=UUID(result["anchor_id"]),
            task_code="PT-001",
            output={
                "segments": [
                    {
                        "segment_ref": result["segment_id"],
                        "corrected_text": "确定性转写",
                        "edits": [],
                        "uncertain_terms": [],
                    }
                ]
            },
        )
        sample = CorrectionSample(session_id=session, correction=spec)
        await scan_corrections(runtime, (sample,))
        (task,) = await tasks("live_segment.correct")
        await execute(task)
        corrected = (await runtime.get_task(task.id)).task.result_manifest
        version = UUID(corrected["result_version_ids"][0])
        entity = uuid4()
        async with database.session_factory.begin() as db:
            db.add(
                FinancialEntity(
                    id=entity,
                    kind="company",
                    namespace="fixture",
                    external_key=str(entity),
                    name="转写",
                )
            )
        target = EntitySample(
            session_id=session,
            segment_id=spec.segment_id,
            raw_version_id=spec.raw_version_id,
            corrected_version_id=version,
            anchor_id=spec.anchor_id,
            entity_ids=(entity,),
        )
        # 第二个原稿未发生实体变化，修订不得重写它所属的主题。
        other = replace(fixture(uuid4()), run_id=run_id, seq=1, start_ms=1)
        second = await seal_audio(database, root, other)
        another = await enqueue_asr(
            runtime,
            stack.providers,
            artifact_id=second,
            audio=AudioSegment.from_wav(
                other.wav, run_id=run_id, seq=1, start_ms=1, sample_count=16
            ),
            sequence_no=1,
        )
        await execute(another.task)
        other_result = (await runtime.get_task(another.task.id)).task.result_manifest
        anchor = spec.anchor_id
        other_anchor = UUID(other_result["anchor_id"])
        entry = {
            "heading": "样本",
            "summary": "初稿",
            "state": "open",
            "anchor_refs": [str(anchor)],
        }
        untouched = {**entry, "summary": "保留", "anchor_refs": [str(other_anchor)]}
        batch = Batch(
            session_id=session,
            fence=1,
            anchor_ids=(anchor, other_anchor),
            delta={
                "base_version_ref": None,
                "continuity_notes": [],
                "operations": [
                    {"op": "APPEND", "local_key": "a", "entry": entry},
                    {"op": "APPEND", "local_key": "b", "entry": untouched},
                ],
            },
        )
        async with database.session_factory.begin() as db:
            base = await publish(db, await freeze_inputs(db, content, batch), content)
            keys = list(
                await db.scalars(
                    select(TimelineEntry.entry_key)
                    .where(TimelineEntry.timeline_version_id == base)
                    .order_by(TimelineEntry.position)
                )
            )
            update = Batch(
                session_id=session,
                fence=1,
                anchor_ids=(anchor,),
                delta={
                    "base_version_ref": str(base),
                    "continuity_notes": [],
                    "operations": [
                        {
                            "op": "UPDATE",
                            "entry_ref": str(keys[0]),
                            "entry": {**entry, "summary": "转写"},
                        }
                    ],
                },
            )
            stale = await freeze_inputs(db, content, update)
            assert not await revision_windows(db, content)

        async def wait(kind: str) -> Task:
            async with asyncio.timeout(10):
                while True:
                    jobs = await tasks(kind)
                    if jobs:
                        break
                    await asyncio.sleep(0.05)
            (job,) = jobs
            return job

        async with live_maintenance(runtime, stack.providers, root, entities=(target,)):
            await execute(await wait(KIND))
        assert not await scan_revisions(runtime, (stale,))
        async with database.session() as db:
            (window,) = await revision_windows(db, content)
            assert window.entry_keys == (keys[0],)
            assert window.anchor_ids == (anchor,)
            fresh = await freeze_inputs(db, content, update)
            assert fresh.corrected == stale.corrected == {anchor: version}
            assert fresh.entity_hash
            assert not stale.entity_hash
        async with database.session_factory.begin() as db:
            item = await db.get(Content, content)
            assert item
            item.archived_at = datetime.now(UTC)
        assert not await scan_revisions(runtime, (fresh,))
        async with database.session_factory.begin() as db:
            item = await db.get(Content, content)
            assert item
            item.archived_at = None
        async with live_maintenance(runtime, stack.providers, root, samples=(stale, fresh)):
            job = await wait("timeline.delta")
            await execute(job)
        revision = UUID(
            (await runtime.get_task(job.id)).task.result_manifest["result_version_ids"][0]
        )
        async with database.session() as db:
            head = await db.get(DocumentVersion, revision)
            assert head
            assert head.parent_version_id == base
            assert head.payload["input_entity_hash"] == fresh.entity_hash
            rows = (
                await db.execute(
                    select(TimelineEntry.entry_key, TimelineEntry.summary)
                    .where(TimelineEntry.timeline_version_id == revision)
                    .order_by(TimelineEntry.position)
                )
            ).all()
            assert rows == [(keys[0], "转写"), (keys[1], "保留")]
            assert not await revision_windows(db, content)
        assert not await scan_revisions(runtime, (fresh,))
    finally:
        await database.dispose()
