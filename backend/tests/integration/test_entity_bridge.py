"""临时 PG17 验证合成校对稿到实体和时间轴快照的交接。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_asr_persistence import fixture

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import (
    Document,
    DocumentVersion,
    FinancialEntity,
    RecordingRun,
    Task,
    VersionEntity,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.timeline.revision import read_inputs
from finintel.transcription import AudioSegment
from finintel.transcription.correction import Correction
from finintel.transcription.entity import KIND, EntitySample, _source, scan_entities
from finintel.transcription.persistence import enqueue_asr
from finintel.transcription.schedule import CorrectionSample, scan_corrections

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_entity_bridge(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path))


async def _verify(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session = await create_live(database)
        _, _, other = await create_live(database)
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
                    name="确定性",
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
        for field, key in [
            ("session_id", other),
            ("raw_version_id", uuid4()),
            ("anchor_id", uuid4()),
            ("corrected_version_id", uuid4()),
        ]:
            await scan_entities(runtime, (target.model_copy(update={field: key}),))
        assert not await tasks(KIND)
        # 在未提交的事务中构造同名歧义，回滚后仅保留原始目录。
        async with database.session() as db:
            db.add(
                FinancialEntity(
                    kind="industry", namespace="fixture", external_key=str(uuid4()), name="确定性"
                )
            )
            await db.flush()
            with pytest.raises(ValueError, match="同名"):
                await _source(db, target, lock=False)
        await asyncio.gather(scan_entities(runtime, (target,)), scan_entities(runtime, (target,)))
        (job,) = await tasks(KIND)
        async with database.session() as db:
            transcript = await db.get(DocumentVersion, version)
            assert transcript
            doc = await db.get(Document, transcript.document_id)
            assert doc
            doc.current_version_id = None
            await db.flush()
            with pytest.raises(ValueError, match="校对版本已变化"):
                await _source(db, target, lock=True)
        await execute(job)
        await scan_entities(runtime, (target,))
        assert len(await tasks(KIND)) == 1
        async with database.session() as db:
            linked = (
                await db.scalars(select(VersionEntity).where(VersionEntity.entity_id == entity))
            ).one()
            assert linked.version_id == version
            assert linked.role == "mention"
            snapshot = await read_inputs(db, content, {spec.anchor_id})
            assert snapshot.entity_hash
            assert snapshot.entities[0].ref == str(entity)
            assert snapshot.corrected == {spec.anchor_id: version}
    finally:
        await database.dispose()
