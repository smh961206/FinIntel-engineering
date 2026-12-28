"""只在本机隔离 PG17 合成场次验证进度快照、任务筛选及定位。"""

import asyncio
import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_coverage_db import seed_ended

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaHold,
    MediaSegment,
    SourceAnchor,
    Task,
    TimelineEntry,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_health import stage_overview
from finintel.live_read import detail_query
from finintel.processing_results import ProcessingSnapshot
from finintel.recording.reclaim_status import protections
from finintel.runtime.service import task_search_filter
from finintel.runtime.task_filters import TaskFilters
from finintel.timeline.progress import read_progress

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要隔离 PG17"),
]


def test_processing_snapshot() -> None:
    asyncio.run(exercise())


def test_progress_requires_matching_asr_evidence_for_every_audio_file() -> None:
    asyncio.run(check_audio_evidence())


async def check_audio_evidence() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        sid = await seed_ended(database)
        other = await seed_ended(database)
        async with database.session() as db:
            live = await db.get_one(LiveSession, sid)
            live.state = "CLOSED"
            foreign = (await db.get_one(LiveSession, other)).content_id
            first, second = await db.scalars(
                select(MediaArtifact.id).where(MediaArtifact.content_id == live.content_id)
            )
            label = "转写未全部成功或仍占用音频"
            now = datetime.now(UTC)

            async def check(blocked: bool) -> None:
                await db.flush()
                row = (await db.execute(detail_query(sid))).one()
                assert row.cleanup_checks[label] is blocked
                assert await db.scalar(select(protections(sid)[label])) is blocked

            await check(True)
            for artifact, content, state, reason, released in (
                (first, live.content_id, "SUCCESS", "asr", now),
                (first, live.content_id, "SUCCESS", "asr", now),
                (second, foreign, "SUCCESS", "asr", now),
                (second, live.content_id, "FAILED", "asr", now),
                (second, live.content_id, "SUCCESS", "other", now),
                (second, live.content_id, "SUCCESS", "asr", None),
            ):
                task = Task(
                    kind="live_segment.asr",
                    content_id=content,
                    state=state,
                    idempotency_key=str(uuid4()),
                )
                db.add(task)
                await db.flush()
                hold = MediaHold(
                    artifact_id=artifact, task_id=task.id, reason=reason, released_at=released
                )
                db.add(hold)
                await check(True)
            hold.released_at = now
            await check(False)
    finally:
        await database.dispose()


async def exercise() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(
            database,
            ((0, 1000, "合成原文"), (1000, 2000, ""), (2000, 3000, "后片")),
            marked_source=True,
        )
        async with database.session() as db:
            live = await db.get(LiveSession, session)
            assert live
            content = live.content_id
            pairs = list(
                await db.execute(
                    select(TranscriptSegment, DocumentVersion)
                    .join(Document, Document.id == TranscriptSegment.raw_document_id)
                    .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
                    .where(TranscriptSegment.content_id == content)
                    .order_by(TranscriptSegment.start_ms.desc())
                )
            )
            line, raw = pairs[-1]
            correction = Document(content_id=content, kind="transcript")
            timeline = Document(content_id=content, kind="timeline")
            db.add_all([correction, timeline])
            await db.flush()
            version = DocumentVersion(
                id=uuid4(),
                document_id=correction.id,
                revision=1,
                origin="ai",
                schema_version="transcript-correction.v1",
                input_hash="a" * 64,
                body=raw.body,
                payload={
                    "simulated": False,
                    "proposals": {"proposals": [{}]},
                    "segment": {"edits": []},
                },
            )
            ref = await db.scalar(
                select(SourceAnchor.id).where(SourceAnchor.source_version_id == raw.id)
            )
            assert ref
            key = uuid4()
            head = DocumentVersion(
                document_id=timeline.id,
                revision=1,
                origin="system",
                schema_version="timeline-live-v1",
                input_hash="b" * 64,
                payload={
                    "simulated": False,
                    "entry_anchors": {str(key): [str(ref)]},
                    "corrected_versions": {str(ref): str(version.id)},
                },
            )
            db.add_all([version, head])
            await db.flush()
            line.corrected_document_id = correction.id
            correction.current_version_id = version.id
            timeline.current_version_id = head.id
            db.add_all(
                [
                    VersionInput(version_id=version.id, input_version_id=raw.id, role="raw_asr"),
                    VersionInput(version_id=head.id, input_version_id=raw.id, role="raw_asr"),
                    VersionCitation(version_id=head.id, anchor_id=ref, position=0),
                    TimelineEntry(
                        timeline_version_id=head.id,
                        entry_key=key,
                        heading="测试",
                        summary="合成样本",
                        state="closed",
                        position=0,
                        start_ms=0,
                        end_ms=1000,
                        anchor_id=ref,
                    ),
                ]
            )
            media = await db.scalar(
                select(MediaSegment).where(MediaSegment.artifact_id == line.artifact_id)
            )
            assert media
            for i in range(11):
                db.add(
                    Task(
                        id=uuid4(),
                        content_id=content,
                        kind="live_segment.asr",
                        state="FAILED" if i < 10 else "QUEUED",
                        idempotency_key=str(uuid4()),
                        control_reason="ASR_INPUT_INVALID",
                        input_manifest={
                            "semantic_inputs": {
                                "content_id": str(content),
                                "artifact_id": str(media.artifact_id),
                                "sequence_no": line.sequence_no,
                                "audio": {
                                    "seq": media.sequence_no,
                                    "run_id": str(media.run_id),
                                    "sample_count": 16000,
                                    "start_ms": 0,
                                },
                            }
                        },
                    )
                )
            await db.flush()
            snap = ProcessingSnapshot()
            await read_progress(db, session, content, processing=snap, media_only=True)
            assert (snap.audio_pieces, snap.recognized, snap.asr_until_ms) == (3, 2, 1000)
            assert snap.asr_gap_end_ms == 2000
            assert (snap.corrected, snap.proposals, snap.accepted, snap.unchanged) == (1, 1, 0, 1)
            assert (snap.topics, snap.topics_until_ms, snap.valid_topic_keys) == (1, 1000, [key])
            (stage,), _ = await stage_overview(db, content, detailed=True)
            assert stage.counts
            assert stage.counts.queued == 1
            assert stage.unrecovered_failures == 10
            assert len(stage.issues) == 8
            assert all(issue.verified_start for issue in stage.issues)
            for term, n in (
                ("本场当前", 11),
                ("本场失败", 10),
                ("本场排队", 1),
                ("本场等待", 1),
                ("本场已取消", 0),
                ("本场已完成", 0),
            ):
                clause = task_search_filter(term, live_scope=True)
                assert clause is not None
                items = await db.scalars(TaskFilters(live_session_id=session).query().where(clause))
                assert len(items.all()) == n, term
            # 待对账仅在明细请求中按任务补查输入。相同序号但旧基线不得跳转。
            for base in (version.id, uuid4()):
                db.add(
                    Task(
                        id=uuid4(),
                        content_id=content,
                        kind="live_segment.correct",
                        state="RETRY_WAITING",
                        idempotency_key=str(uuid4()),
                        control_reason="unknown_external_side_effect",
                        input_manifest={
                            "semantic_inputs": {
                                "content_id": str(content),
                                "segment_id": str(line.id),
                                "anchor_id": str(ref),
                                "raw_version_id": str(raw.id),
                                "base_version_id": str(base),
                            }
                        },
                    )
                )
            await db.flush()
            (_, correction_stage), _ = await stage_overview(db, content, detailed=True)
            assert correction_stage.reconciling == 2
            assert correction_stage.pending == 0
            assert sorted(i.verified_start for i in correction_stage.issues) == [False, True]
            assert all(i.start_ms is None for i in correction_stage.issues if not i.verified_start)
            # 同窗后一次成功覆盖旧失败，另两窗分别有积压和失败。
            for i, state in enumerate(("FAILED", "SUCCESS", "QUEUED", "FAILED")):
                db.add(
                    Task(
                        id=uuid4(),
                        content_id=content,
                        kind="live.topics",
                        created_at=datetime(2026, 12, 20, 1, 0, i, tzinfo=UTC),
                        state=state,
                        idempotency_key=str(uuid4()),
                        input_manifest={
                            "topic_window_hash": str(max(i, 1)) * 64,
                            "semantic_inputs": {"session_id": str(session), "code": "PT-003"},
                        },
                        result_manifest={"result_version_ids": [str(head.id)]}
                        if state == "SUCCESS"
                        else {},
                    )
                )
                await db.flush()
            again = ProcessingSnapshot()
            await read_progress(db, session, content, processing=again)
            assert (again.topic_windows, again.topic_waiting, again.topic_failed) == (1, 1, 1)
            assert again.topics == 1
            assert not db.dirty
            assert not db.new
            await db.rollback()
    finally:
        await database.dispose()
