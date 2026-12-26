"""仅限迁移后的临时 PostgreSQL，样本与发布在同一回滚事务。"""

import asyncio
import os
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from finintel.db.models import (
    Content,
    Creator,
    Document,
    DocumentVersion,
    DomainEvent,
    FinancialEntity,
    LiveSession,
    PlatformAccount,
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
from finintel.recording.lease import PgLeaseStore
from finintel.runtime.errors import TaskSuperseded
from finintel.timeline import Batch, Gap, freeze_inputs
from finintel.timeline.coverage import read_coverage
from finintel.timeline.live_window import next_window
from finintel.timeline.persistence import _lock_session, publish
from finintel.timeline.revision import read_inputs

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif("M004_APP_ASYNC_DSN" not in os.environ, reason="需要临时 PG17"),
]


def test_publish_and_conflicts() -> None:
    asyncio.run(_publish())


def test_timeline_transaction_does_not_block_recording_heartbeat() -> None:
    from live_fixture import create_live

    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            creator, content, sid = await create_live(database)
            store = PgLeaseStore(database)
            ticket = await store.acquire(creator, sid, {"synthetic": True, "start_ms": 0})
            batch = Batch(session_id=sid, fence=ticket.fence, anchor_ids=(), delta={})
            async with database.session_factory.begin() as publishing:
                await _lock_session(publishing, batch, content)
                # 发布事务不提交，在另一条 PG 连接上真实续租并登记进度。
                async with asyncio.timeout(3):
                    await store.update(ticket, {"media_started": True})
                with pytest.raises(ValueError, match="录制代次"):
                    await _lock_session(
                        publishing, batch.model_copy(update={"fence": ticket.fence + 1}), content
                    )
            await store.update(ticket, {}, terminal="FAILED")
        finally:
            await database.dispose()

    asyncio.run(scenario())


def test_live_window_waits_for_its_own_input_versions() -> None:
    from test_coverage_db import seed_ended

    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            sid = await seed_ended(database)
            async with database.session() as db:
                coverage = await read_coverage(db, sid)
                cid = coverage.content_id
                (line,) = coverage.lines
                segment = await db.scalar(
                    select(TranscriptSegment.id).where(TranscriptSegment.content_id == cid)
                )
                assert segment
                ids = {
                    "segment_id": str(segment),
                    "raw_version_id": str(line.raw_version_id),
                    "anchor_id": str(line.anchor_id),
                }
                asr = Task(
                    kind="live_segment.asr",
                    content_id=cid,
                    state="SUCCESS",
                    idempotency_key=str(uuid4()),
                    result_manifest={**ids, "simulated": False},
                )
                db.add(asr)
                await db.flush()
                # 未授权校对的历史场次及单场试用可继续使用原稿。
                assert await next_window(db, sid, simulated=False)
                with patch("finintel.timeline.live_window.authorized_session", return_value=None):
                    assert await next_window(db, sid, simulated=False, account_mode=True)
                with patch("finintel.timeline.live_window.authorized_session", return_value=sid):
                    assert not await next_window(db, sid, simulated=False, account_mode=True)
                    correction = Task(
                        kind="live_segment.correct",
                        content_id=cid,
                        state="RUNNING",
                        idempotency_key=str(uuid4()),
                        input_manifest={"scope_key": str(segment), "semantic_inputs": ids},
                    )
                    db.add(correction)
                    await db.flush()
                    assert not await next_window(db, sid, simulated=False, account_mode=True)
                    assert not await next_window(db, sid, simulated=False)
                    assert await next_window(db, sid)  # 离线重放沿用原协议。
                    correction.state = "RETRY_WAITING"
                    correction.control_reason = "unknown_external_side_effect"
                    await db.flush()
                    assert await next_window(db, sid, simulated=False, account_mode=True)
                    correction.state = "FAILED"
                    await db.flush()
                    assert await next_window(db, sid, simulated=False, account_mode=True)
                correction.kind = "live_segment.classify_entities"
                correction.state = "RUNNING"
                correction.control_reason = None
                await db.flush()
                assert not await next_window(db, sid, simulated=False)
                correction.input_manifest = {"scope_key": str(uuid4())}
                await db.flush()
                window = await next_window(db, sid, simulated=False)
                assert window
                batch = window.replay({"base_version_ref": None})
                for updates in ({"corrected": {line.anchor_id: uuid4()}}, {"entity_hash": "old"}):
                    with pytest.raises(TaskSuperseded, match="校对版本或实体"):
                        await publish(db, batch.model_copy(update=updates), cid, simulated=False)
                assert not await db.scalar(
                    select(Document.id).where(
                        Document.content_id == cid, Document.kind == "timeline"
                    )
                )
        finally:
            await database.dispose()

    asyncio.run(scenario())


async def _publish() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    now = datetime.now(UTC)
    creator, account, content, session, doc, source, anchor = [uuid4() for _ in range(7)]
    try:
        async with database.session() as db:
            for row in (
                Creator(id=creator, name="离线样本"),
                PlatformAccount(
                    id=account, creator_id=creator, platform="bilibili", external_uid=str(account)
                ),
                Content(id=content, creator_id=creator, kind="live", title="测试", state="active"),
                LiveSession(
                    id=session,
                    creator_id=creator,
                    account_id=account,
                    content_id=content,
                    room_id="1",
                    platform_state="OFFLINE",
                    state="FINALIZING",
                    detected_at=now,
                    clock_origin_at=now,
                ),
                RecordingRun(
                    session_id=session, run_no=1, fence=5, state="STOPPED", started_at=now
                ),
                Document(id=doc, kind="raw_asr", content_id=content),
                DocumentVersion(
                    id=source,
                    document_id=doc,
                    revision=1,
                    origin="source",
                    schema_version="1",
                    input_hash="x" * 64,
                ),
                SourceAnchor(
                    id=UUID(int=1),
                    source_version_id=source,
                    start_ms=100,
                    end_ms=1500,
                    part_no=1,
                    precision="SEGMENT",
                    quote_text="",
                ),
                SourceAnchor(
                    id=anchor,
                    source_version_id=source,
                    start_ms=100,
                    end_ms=1500,
                    part_no=1,
                    precision="SEGMENT",
                    quote_text="原文",
                ),
                TranscriptSegment(
                    content_id=content,
                    raw_document_id=doc,
                    sequence_no=0,
                    start_ms=100,
                    end_ms=1500,
                    part_no=1,
                    precision="SEGMENT",
                ),
            ):
                db.add(row)
                await db.flush()
            raw = await db.get(Document, doc)
            assert raw
            raw.current_version_id = source
            await db.flush()
            batch = Batch(
                session_id=session,
                fence=5,
                anchor_ids=(anchor,),
                missing_ranges=(Gap(start_ms=0, end_ms=100, reason="等待转写"),),
                delta={
                    "base_version_ref": None,
                    "operations": [
                        {
                            "op": "APPEND",
                            "local_key": "a",
                            "entry": {
                                "heading": "首段",
                                "summary": "内容",
                                "anchor_refs": [str(anchor)],
                                "state": "open",
                            },
                        }
                    ],
                    "continuity_notes": [],
                },
            )
            live = await db.get(LiveSession, session)
            assert live
            live.state = "ACTIVE"
            await db.flush()
            assert await next_window(db, session) is None
            live.state = "FINALIZING"
            await db.flush()
            window = await next_window(db, session)
            assert window is not None
            assert window.anchor_ids == (anchor,)
            assert window.fence == 5
            assert window.replay(batch.delta).anchor_ids == batch.anchor_ids
            with pytest.raises(ValueError, match="基线"):
                window.replay({"base_version_ref": str(uuid4())})
            version = await publish(db, batch, content)
            await db.flush()
            assert await next_window(db, session) is None
            assert await publish(db, batch, content) == version
            entry = await db.scalar(
                select(TimelineEntry).where(TimelineEntry.timeline_version_id == version)
            )
            assert entry
            assert (entry.start_ms, entry.end_ms) == (100, 1500)
            assert (
                await db.scalar(
                    select(VersionCitation.anchor_id).where(VersionCitation.version_id == version)
                )
                == anchor
            )
            assert await db.scalar(
                select(DomainEvent).where(
                    DomainEvent.topic == "timeline.created",
                    DomainEvent.payload["version_id"].astext == str(version),
                )
            )
            with pytest.raises(ValueError, match="代次"):
                await publish(db, batch.model_copy(update={"fence": 4}), content)
            closing = batch.model_copy(
                update={
                    "delta": {
                        "base_version_ref": str(version),
                        "operations": [{"op": "CLOSE", "entry_ref": str(entry.entry_key)}],
                        "continuity_notes": [],
                    }
                }
            )
            closed = await publish(db, closing, content)
            assert closed != version
            with pytest.raises(ValueError, match="基线"):
                await publish(db, batch, content)
            # 回填首个主题之前的缺口。校对和实体必须属于迟到版本。
            late_doc, late_raw, late_anchor, corrected, correction, entity = [
                uuid4() for _ in range(6)
            ]
            for item in (
                Document(id=late_doc, kind="raw_asr", content_id=content),
                DocumentVersion(
                    id=late_raw,
                    document_id=late_doc,
                    revision=1,
                    origin="source",
                    body="原始稿",
                    schema_version="1",
                    input_hash="a" * 64,
                ),
                SourceAnchor(
                    id=late_anchor,
                    source_version_id=late_raw,
                    start_ms=0,
                    end_ms=100,
                    part_no=1,
                    precision="SEGMENT",
                    quote_text="原始稿",
                ),
                Document(id=corrected, kind="transcript", content_id=content),
                DocumentVersion(
                    id=correction,
                    document_id=corrected,
                    revision=1,
                    origin="human",
                    body="校对稿",
                    schema_version="1",
                    input_hash="b" * 64,
                ),
                VersionInput(version_id=correction, input_version_id=late_raw, role="raw_asr"),
                VersionCitation(version_id=correction, anchor_id=late_anchor, position=0),
                TranscriptSegment(
                    content_id=content,
                    raw_document_id=late_doc,
                    corrected_document_id=corrected,
                    sequence_no=1,
                    start_ms=0,
                    end_ms=100,
                    part_no=1,
                    precision="SEGMENT",
                ),
                FinancialEntity(
                    id=entity,
                    kind="company",
                    namespace="fixture",
                    external_key=str(entity),
                    name="测试企业",
                ),
            ):
                db.add(item)
                await db.flush()
            for key, head in ((late_doc, late_raw), (corrected, correction)):
                target = await db.get(Document, key)
                assert target
                target.current_version_id = head
            await db.flush()
            late = Batch(
                session_id=session,
                fence=5,
                anchor_ids=(late_anchor,),
                delta={
                    "base_version_ref": str(closed),
                    "operations": [
                        {
                            "op": "APPEND",
                            "local_key": "b",
                            "entry": {
                                "heading": "迟到",
                                "summary": "校对摘要",
                                "state": "open",
                                "anchor_refs": [str(late_anchor)],
                            },
                        }
                    ],
                    "continuity_notes": [],
                },
            )
            with pytest.raises(ValueError, match="校对版本"):
                await publish(db, late, content)
            frozen = await freeze_inputs(db, content, late)
            assert frozen.corrected == {late_anchor: correction}
            db.add(VersionEntity(version_id=correction, entity_id=entity, role="mention"))
            await db.flush()
            with pytest.raises(ValueError, match="实体输入"):
                await publish(db, frozen, content)
            locked = await freeze_inputs(db, content, late)
            inputs = await read_inputs(db, content, {late_anchor})
            assert inputs.entities[0].name == "测试企业"
            assert inputs.text[late_anchor] == "校对稿"
            result = await publish(db, locked, content)
            old = await db.get(DocumentVersion, closed)
            assert old
            assert old.payload["missing_ranges"]
            updated = await db.get(DocumentVersion, result)
            assert updated
            assert updated.parent_version_id == closed
            assert updated.payload["missing_ranges"] == []
            assert updated.payload["filled_ranges"] == old.payload["missing_ranges"]
            assert await db.scalar(
                select(VersionInput.version_id).where(
                    VersionInput.version_id == result, VersionInput.input_version_id == correction
                )
            )
            assert list(
                await db.scalars(
                    select(TimelineEntry.heading)
                    .where(TimelineEntry.timeline_version_id == result)
                    .order_by(TimelineEntry.position)
                )
            ) == ["迟到", "首段"]
            await db.rollback()
    finally:
        await database.engine.dispose()
