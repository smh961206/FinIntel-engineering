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
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome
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


@pytest.mark.parametrize("change", ["none", "manual", "archive_raw", "catalog", "ambiguous"])
def test_entity_bridge(tmp_path: Path, change: str) -> None:
    asyncio.run(_verify(tmp_path, change))


async def _verify(root: Path, change: str) -> None:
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
        # 多个测试共享临时库，避免同名实体干扰其他样本。
        name = {
            "none": "确定性",
            "manual": "确定",
            "archive_raw": "性转写",
            "catalog": "定性转",
            "ambiguous": "确定性转",
        }[change]
        async with database.session_factory.begin() as db:
            db.add(
                FinancialEntity(
                    id=entity,
                    kind="company",
                    namespace="fixture",
                    external_key=str(entity),
                    name=name,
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
                    kind="industry", namespace="fixture", external_key=str(uuid4()), name=name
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
        if change != "none":
            # 允许真实处理器完成读取，提交人工变更之后才放行发布事务。
            handler = worker.task_worker.handlers[KIND]
            prepared = asyncio.Event()
            resume = asyncio.Event()

            class PausedHandler:
                async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
                    outcome = await handler.execute(context)
                    prepared.set()
                    await resume.wait()
                    return outcome

            worker.task_worker.handlers[KIND] = PausedHandler()
            manual = uuid4()
            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                execution = group.create_task(
                    worker.task_worker.execute(
                        task_id=job.id, dispatch_generation=1, worker_id="late-entity"
                    )
                )
                await prepared.wait()
                async with database.session_factory.begin() as db:
                    if change == "manual":
                        head = await db.get(Document, transcript.document_id, with_for_update=True)
                        assert head
                        db.add(
                            DocumentVersion(
                                id=manual,
                                document_id=head.id,
                                parent_version_id=version,
                                origin="human",
                                revision=2,
                                body="人工校订",
                                schema_version="human.v1",
                                input_hash="1" * 64,
                            )
                        )
                        await db.flush()
                        head.current_version_id = manual
                    elif change == "catalog":
                        row = await db.get(FinancialEntity, entity)
                        assert row
                        row.external_key = str(uuid4())
                    elif change == "ambiguous":
                        db.add(
                            FinancialEntity(
                                kind="industry",
                                namespace="fixture",
                                external_key=str(uuid4()),
                                name=name,
                            )
                        )
                    else:
                        original = await db.get(DocumentVersion, spec.raw_version_id)
                        assert original
                        raw_doc = await db.get(Document, original.document_id, with_for_update=True)
                        assert raw_doc
                        raw_doc.state = "archived"
                resume.set()
            assert execution.result() == "failed:publication_failed"
            (failed,) = await tasks(KIND)
            assert failed.id == job.id
            assert failed.state == "FAILED"
            async with database.session() as db:
                current = await db.get(Document, transcript.document_id)
                assert current
                assert current.current_version_id == (manual if change == "manual" else version)
                assert not await db.scalar(
                    select(VersionEntity.entity_id).where(VersionEntity.entity_id == entity)
                )
            worker.task_worker.handlers[KIND] = handler
            await scan_entities(runtime, (target,))
            if change != "catalog":
                assert len(await tasks(KIND)) == 1
                return
            # 外部目录键变化产生新摘要，旧任务保留失败，新证据仅允许一次发布。
            jobs = await tasks(KIND)
            assert len(jobs) == 2
            job = next(t for t in jobs if t.id != failed.id)
            assert (
                job.input_manifest["semantic_inputs"]["digest"]
                != failed.input_manifest["semantic_inputs"]["digest"]
            )
        await execute(job)
        await scan_entities(runtime, (target,))
        assert len(await tasks(KIND)) == (2 if change == "catalog" else 1)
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
        # 独立事务模拟归档后读、发布复核与撤销归档。历史关联保留，但不得复用失效稿。
        for key in (spec.raw_version_id, version):
            async with database.session() as db:
                source = await db.get(DocumentVersion, key)
                assert source
                document = await db.get(Document, source.document_id)
                assert document
                document.state = "archived"
                await db.flush()
                for lock in (False, True):
                    reason = "原稿已失效" if key == spec.raw_version_id else "校对稿已失效"
                    with pytest.raises(ValueError, match=reason):
                        await read_inputs(db, content, {spec.anchor_id}, lock=lock)
                await db.rollback()
            async with database.session() as db:
                restored = await read_inputs(db, content, {spec.anchor_id}, lock=True)
                assert restored == snapshot
    finally:
        await database.dispose()
