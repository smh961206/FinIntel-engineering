"""从 FFmpeg 合成流到只读诊断、补投和下播报告的跨模块验证。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_cli import inspect_live
from live_fixture import create_live
from sqlalchemy import select
from test_live_pipeline import synthetic

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import (
    DocumentVersion,
    FinancialEntity,
    LiveSession,
    RecordingRun,
    SearchChunk,
    Task,
    VersionCitation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_maintenance import live_maintenance
from finintel.recording.dispatch import audio_dispatch_confirmed, dispatch_audio
from finintel.recording.lease import PgLeaseStore
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import RerunNotAllowed
from finintel.timeline.partial_report import KIND
from finintel.timeline.report_index import KIND as INDEX_KIND
from finintel.timeline.report_index import REVISION
from finintel.timeline.revision import read_inputs
from finintel.transcription.correction import Correction
from finintel.transcription.entity import KIND as ENTITY_KIND
from finintel.transcription.entity import EntitySample
from finintel.transcription.schedule import CorrectionSample

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


async def _cli(root: Path, run: UUID, code: int, *, decode: bool = False) -> None:
    report = await inspect_live(
        "diagnose_tail", code, str(run), *(["--decode"] if decode else []), root=root
    )
    if code == 2:
        assert report["error"] == "ValueError"
        return
    assert report["run_id"] == str(run)
    assert report["needs_review"] == bool(code)
    video = next(item for item in report["findings"] if item["name"] == "video-000000.mkv")
    assert video["status"] == ("CORRUPT" if code else "MATCH")
    assert video["decode"] == ("DECODED" if decode and code == 0 else "NOT_RUN")


def test_closeout(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path.resolve(), synthetic(8)))


async def _verify(root: Path, source: bytes) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, session = await create_live(database)
        capture = await RecorderSupervisor(root, PgLeaseStore(database)).capture(
            Session(session, datetime.now(UTC)), creator, source, start_ms=0
        )
        await _cli(root, capture.run_id, 0)
        await _cli(root, capture.run_id, 0, decode=True)
        await _cli(root, uuid4(), 2)
        for offset, expected, code in [(1000, "FOUND", 0), (9000, "NO_FRAME", 1)]:
            check = await inspect_live(
                "diagnose_tail", code, str(capture.run_id), "--seek-ms", str(offset), root=root
            )
            video_check = next(
                item for item in check["findings"] if item["name"] == "video-000000.mkv"
            )
            assert video_check["status"] == "MATCH"
            assert video_check["seek"] == expected
            assert video_check["seek_ms"] == offset
        app, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        # 已投完所有批次但尚未确认最终清单，重启后应立即补验，不回拨下播时间。
        (original_asr,) = await dispatch_audio(app.runtime, stack.providers, root, capture.run_id)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            run = await db.get(RecordingRun, capture.run_id)
            assert live
            assert run
            assert audio_dispatch_confirmed(run.process_info)
            run.process_info = {**run.process_info, "audio_dispatch_sha256": "0" * 64}
            live.state, live.platform_state, live.ended_at = (
                "FINALIZING",
                "OFFLINE",
                datetime.now(UTC),
            )

        async def wait_for_task(kind: str, *, exclude: UUID | None = None) -> Task:
            async with asyncio.timeout(15):
                while True:
                    async with database.session() as db:
                        task = await db.scalar(
                            select(Task).where(
                                Task.content_id == content, Task.kind == kind, Task.id != exclude
                            )
                        )
                        if task:
                            return task
                    await asyncio.sleep(0.1)

        async def execute(task: Task) -> str:
            return await app.task_worker.execute(
                task_id=task.id, dispatch_generation=task.dispatch_generation, worker_id="closeout"
            )

        async with live_maintenance(app.runtime, stack.providers, root):
            asr = await wait_for_task("live_segment.asr")
            assert asr.id == original_asr.task.id
            assert await execute(asr) == "completed:SUCCESS"
            report = await wait_for_task(KIND)
            async with database.session() as db:
                current = await db.get(RecordingRun, capture.run_id)
                assert current
                assert audio_dispatch_confirmed(current.process_info)
            assert await execute(report) == "completed:PARTIAL_SUCCESS"
            indexing = await wait_for_task(INDEX_KIND)
            assert await execute(indexing) == "completed:SUCCESS"
        # 先按原稿发布，再验证晚到校对自动触发新版报告及其索引。
        initial = (await app.runtime.get_task(report.id)).task.result_manifest
        raw = (await app.runtime.get_task(asr.id)).task.result_manifest
        sample = CorrectionSample(
            session_id=session,
            correction=Correction(
                segment_id=UUID(raw["segment_id"]),
                raw_version_id=UUID(raw["raw_version_id"]),
                anchor_id=UUID(raw["anchor_id"]),
                task_code="PT-001",
                output={
                    "segments": [
                        {
                            "segment_ref": raw["segment_id"],
                            "corrected_text": "确定性转写。",
                            "uncertain_terms": [],
                            "edits": [
                                {
                                    "start": 4,
                                    "end": 5,
                                    "original": "写",
                                    "replacement": "写。",
                                    "reason": "句末标点",
                                    "kind": "punctuation",
                                }
                            ],
                        }
                    ]
                },
            ),
        )
        async with live_maintenance(app.runtime, stack.providers, root, corrections=(sample,)):
            correction = await wait_for_task("live_segment.correct")
            assert await execute(correction) == "completed:SUCCESS"
            revised = await wait_for_task(KIND, exclude=report.id)
            assert await execute(revised) == "completed:PARTIAL_SUCCESS"
            new_index = await wait_for_task(INDEX_KIND, exclude=indexing.id)
            assert await execute(new_index) == "completed:SUCCESS"
        # 实体样本只能引用已发布校对稿，时间轴仍按原稿锚点读取。
        corrected = (await app.runtime.get_task(correction.id)).task.result_manifest
        entity = uuid4()
        anchor = sample.correction.anchor_id
        async with database.session_factory.begin() as db:
            db.add(
                FinancialEntity(
                    id=entity,
                    name="确定性转写",
                    kind="topic",
                    namespace="fixture",
                    external_key=str(entity),
                )
            )
            before = await read_inputs(db, content, {anchor})
            assert before.entity_hash is None
        link = EntitySample(
            session_id=session,
            segment_id=sample.correction.segment_id,
            raw_version_id=sample.correction.raw_version_id,
            corrected_version_id=UUID(corrected["result_version_ids"][0]),
            anchor_id=anchor,
            entity_ids=(entity,),
        )
        async with live_maintenance(app.runtime, stack.providers, root, entities=(link,)):
            classify = await wait_for_task(ENTITY_KIND)
            assert await execute(classify) == "completed:SUCCESS"
        with pytest.raises(RerunNotAllowed):
            await app.runtime.rerun(
                classify.id,
                stage="classify_entities",
                use_latest_config=False,
                reason="拒绝绕过版本检查",
            )
        async with database.session() as db:
            after = await read_inputs(db, content, {anchor})
            assert after.corrected == before.corrected == {anchor: link.corrected_version_id}
            assert after.text == before.text == {anchor: "确定性转写。"}
            assert after.entity_hash is not None
            assert [ref.ref for ref in after.entities] == [str(entity)]
        result = (await app.runtime.get_task(revised.id)).task.result_manifest
        async with database.session() as db:
            version = await db.get(DocumentVersion, UUID(result["result_version_ids"][0]))
            assert version
            old = await db.get(DocumentVersion, UUID(initial["result_version_ids"][0]))
            assert old
            assert version.document_id == old.document_id
            assert version.revision == old.revision + 1
            assert "确定性转写。" not in old.body
            assert "确定性转写。" in version.body
            assert version.payload["coverage"]["corrected_ms"] > 0
            assert version.payload["coverage"]["transcribed_ms"] > 0
            # 只查本次部分报告，要求文本能回到同一版本的原文锚点。
            assert await db.scalar(
                select(SearchChunk.id)
                .join(
                    VersionCitation,
                    (VersionCitation.version_id == SearchChunk.version_id)
                    & (VersionCitation.anchor_id == SearchChunk.anchor_id),
                )
                .where(
                    SearchChunk.version_id == version.id,
                    SearchChunk.index_revision == REVISION,
                    SearchChunk.body.contains("确定性转写"),
                )
            )
        hit = await inspect_live(
            "trace_report", 0, str(session), "--limit", "1", query="确定性转写"
        )
        assert hit["version_id"] == str(version.id)
        (item,) = hit["items"]
        assert item["raw_version_id"] == raw["raw_version_id"]
        assert item["anchor_id"] == raw["anchor_id"]
        assert item["artifact_id"] == asr.input_manifest["semantic_inputs"]["artifact_id"]
        assert 0 <= item["start_ms"] < item["end_ms"]
        assert item["audio_status"] == "NOT_CHECKED"
        assert item["video_mapping"]["status"] in {"MAPPED", "INCOMPLETE"}

        async def check_audio(expected: str) -> None:
            traced = await inspect_live(
                "trace_report", 0, str(session), "--limit", "1", root=root, query="确定性转写"
            )
            assert traced["version_id"] == hit["version_id"]
            assert traced["items"] == [{**item, "audio_status": expected}]

        await check_audio("VERIFIED")
        (wav,) = (root / "audio").glob("*/*.wav")
        saved = wav.read_bytes()
        wav.write_bytes(b"X" + saved[1:])
        await check_audio("CORRUPT")
        wav.rename(root / "missing.wav")
        await check_audio("MISSING")
        miss = await inspect_live("trace_report", 1, str(session), query="没有这段文字")
        assert miss["items"] == []
        await inspect_live("trace_report", 2, str(uuid4()), query="确定性转写")
        video = root / capture.run_id.hex / "video-000000.mkv"
        damaged = b"X" + video.read_bytes()[1:]
        video.write_bytes(damaged)
        await _cli(root, capture.run_id, 1, decode=True)
        assert video.read_bytes() == damaged
    finally:
        await database.dispose()
