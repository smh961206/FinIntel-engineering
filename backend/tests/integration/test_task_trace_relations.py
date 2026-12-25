"""冻结版本输入与系统修订共同决定文字处理任务的双向业务关联。"""

import asyncio
import os
from collections.abc import Iterable
from uuid import uuid4

import pytest

from finintel.db.models import (
    AgentRun,
    Content,
    Creator,
    Document,
    DocumentVersion,
    Task,
    TaskAttempt,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.task_trace import _relations
from finintel.runtime.trace_models import TaskRelation

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_relations_follow_immutable_version_inputs_in_both_directions() -> None:
    asyncio.run(_run_relations())


async def _run_relations() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        async with database.session() as db, db.begin():
            creator, content = uuid4(), uuid4()
            db.add(Creator(id=creator, name="版本关联测试"))
            await db.flush()
            db.add(
                Content(
                    id=content, creator_id=creator, kind="live", title="合成直播", state="active"
                )
            )
            await db.flush()

            async def task(kind: str) -> Task:
                value = Task(
                    id=uuid4(),
                    kind=kind,
                    content_id=content,
                    state="SUCCESS",
                    idempotency_key=str(uuid4()),
                    input_manifest={},
                    result_manifest={},
                )
                db.add(value)
                await db.flush()
                return value

            asr, correction, reading, local_noop, calibrated_reading = (
                await task("live_segment.asr"),
                await task("live_segment.correct"),
                await task("transcript.reading_layout"),
                await task("live_segment.correct"),
                await task("transcript.reading_layout"),
            )
            await task("transcript.pause_check")
            runs = {}
            for owner, kind in (
                (asr, "asr"),
                (correction, "PT-025"),
                (reading, "PT-026"),
                (calibrated_reading, "PT-026"),
            ):
                attempt = TaskAttempt(
                    task_id=owner.id,
                    attempt_no=1,
                    fence=1,
                    dispatch_generation=0,
                    state="SUCCEEDED",
                )
                db.add(attempt)
                await db.flush()
                run = AgentRun(
                    task_attempt_id=attempt.id,
                    agent_kind=kind,
                    model_snapshot={},
                    input_manifest={},
                    state="SUCCEEDED",
                )
                db.add(run)
                await db.flush()
                runs[owner.id] = run.id

            raw_doc, corrected_doc, reading_doc, noop_doc, calibrated_reading_doc = (
                uuid4(),
                uuid4(),
                uuid4(),
                uuid4(),
                uuid4(),
            )
            db.add_all(
                [
                    Document(id=raw_doc, kind="raw_asr", content_id=content),
                    Document(id=corrected_doc, kind="transcript", content_id=content),
                    Document(id=reading_doc, kind="transcript", content_id=content),
                    Document(id=noop_doc, kind="transcript", content_id=content),
                    Document(id=calibrated_reading_doc, kind="transcript", content_id=content),
                ]
            )
            await db.flush()
            raw, corrected, layout, noop = uuid4(), uuid4(), uuid4(), uuid4()
            calibrated_of_ai, noop_calibrated = uuid4(), uuid4()
            noop_calibrated_tip, calibrated_layout = uuid4(), uuid4()
            db.add_all(
                [
                    DocumentVersion(
                        id=raw,
                        document_id=raw_doc,
                        revision=1,
                        origin="ai",
                        body="原始转写",
                        schema_version="raw_asr.v1",
                        input_hash="raw",
                        agent_run_id=runs[asr.id],
                    ),
                    DocumentVersion(
                        id=corrected,
                        document_id=corrected_doc,
                        revision=1,
                        origin="ai",
                        body="校对后",
                        schema_version="transcript-correction.v1",
                        input_hash="corrected",
                        agent_run_id=runs[correction.id],
                    ),
                    DocumentVersion(
                        id=layout,
                        document_id=reading_doc,
                        revision=1,
                        origin="ai",
                        body="",
                        schema_version="transcript-reading.v1",
                        input_hash="reading",
                        agent_run_id=runs[reading.id],
                    ),
                    DocumentVersion(
                        id=noop,
                        document_id=noop_doc,
                        revision=1,
                        origin="system",
                        body="本地保留原稿",
                        schema_version="transcript-correction.v1",
                        input_hash="noop",
                        agent_run_id=None,
                    ),
                    DocumentVersion(
                        id=calibrated_of_ai,
                        document_id=corrected_doc,
                        revision=2,
                        parent_version_id=corrected,
                        origin="system",
                        body="校对后",
                        schema_version="transcript-correction.v1",
                        input_hash="calibrated-ai",
                        agent_run_id=None,
                        change_reason="根据已封存音频包时间校正补投偏移，原文与历史版本保留",
                    ),
                    DocumentVersion(
                        id=noop_calibrated,
                        document_id=noop_doc,
                        revision=2,
                        parent_version_id=noop,
                        origin="system",
                        body="本地保留原稿",
                        schema_version="transcript-correction.v1",
                        input_hash="calibrated-noop-1",
                        agent_run_id=None,
                    ),
                    DocumentVersion(
                        id=noop_calibrated_tip,
                        document_id=noop_doc,
                        revision=3,
                        parent_version_id=noop_calibrated,
                        origin="system",
                        body="本地保留原稿",
                        schema_version="transcript-correction.v1",
                        input_hash="calibrated-noop-2",
                        agent_run_id=None,
                    ),
                    DocumentVersion(
                        id=calibrated_layout,
                        document_id=calibrated_reading_doc,
                        revision=1,
                        origin="ai",
                        body="",
                        schema_version="transcript-reading.v1",
                        input_hash="calibrated-reading",
                        agent_run_id=runs[calibrated_reading.id],
                    ),
                ]
            )
            await db.flush()
            db.add_all(
                [
                    VersionInput(version_id=corrected, input_version_id=raw, role="raw_asr"),
                    VersionInput(
                        version_id=layout, input_version_id=corrected, role="reading_source"
                    ),
                    VersionInput(version_id=noop, input_version_id=raw, role="raw_asr"),
                    VersionInput(version_id=layout, input_version_id=noop, role="reading_source"),
                    VersionInput(
                        version_id=calibrated_layout,
                        input_version_id=calibrated_of_ai,
                        role="reading_source",
                    ),
                    VersionInput(
                        version_id=calibrated_layout,
                        input_version_id=noop_calibrated_tip,
                        role="reading_source",
                    ),
                ]
            )
            for owner, result in (
                (asr, raw),
                (correction, corrected),
                (reading, layout),
                (calibrated_reading, calibrated_layout),
            ):
                owner.result_manifest = {"result_version_ids": [str(result)]}
            local_noop.result_manifest = {"result_version_ids": [str(noop)]}
            await db.flush()

            correction_links = _links((await _relations(db, correction.id, 10, None)).items)
            assert {(item.id, item.relation, item.business_role) for item in correction_links} == {
                (asr.id, "upstream", "source_transcript"),
                (reading.id, "downstream", "reading_layout"),
                (calibrated_reading.id, "downstream", "reading_layout"),
            }
            asr_links = _links((await _relations(db, asr.id, 10, None)).items)
            assert {(item.id, item.business_role) for item in asr_links} == {
                (correction.id, "correction"),
                (local_noop.id, "correction"),
            }
            reading_links = _links((await _relations(db, reading.id, 10, None)).items)
            assert {(item.id, item.business_role) for item in reading_links} == {
                (correction.id, "source_corrections"),
                (local_noop.id, "source_corrections"),
            }
            noop_links = _links((await _relations(db, local_noop.id, 10, None)).items)
            assert {(item.id, item.relation, item.business_role) for item in noop_links} == {
                (asr.id, "upstream", "source_transcript"),
                (reading.id, "downstream", "reading_layout"),
                (calibrated_reading.id, "downstream", "reading_layout"),
            }
            calibrated_links = _links((await _relations(db, calibrated_reading.id, 10, None)).items)
            assert {(item.id, item.relation, item.business_role) for item in calibrated_links} == {
                (correction.id, "upstream", "source_corrections"),
                (local_noop.id, "upstream", "source_corrections"),
            }
    finally:
        await database.dispose()


def _links(items: Iterable[object]) -> list[TaskRelation]:
    return [TaskRelation.model_validate(item) for item in items]


def test_summary_relations_follow_frozen_group_and_source_runs() -> None:
    asyncio.run(_run_summary_relations())


async def _run_summary_relations() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        async with database.session() as db, db.begin():
            creator, content = uuid4(), uuid4()
            db.add(Creator(id=creator, name="总结关联测试"))
            await db.flush()
            db.add(
                Content(
                    id=content,
                    creator_id=creator,
                    kind="live",
                    title="总结关联直播",
                    state="active",
                )
            )
            await db.flush()

            def summary(scope: str, digest: str, *, code: str = "PT-010") -> Task:
                return Task(
                    id=uuid4(),
                    kind="live.summary",
                    content_id=content,
                    state="SUCCESS",
                    idempotency_key=str(uuid4()),
                    input_manifest={
                        "scope_key": scope,
                        "semantic_inputs": {"code": code, "digest": digest},
                    },
                    result_manifest={},
                )

            leaf = summary("session", "a" * 64)
            sibling = summary("session", "a" * 64)
            publisher = summary("session", "a" * 64)
            other_digest = summary("session", "b" * 64)
            timeline = summary("session", "a" * 64, code="PT-004")
            db.add_all([leaf, sibling, publisher, other_digest, timeline])
            await db.flush()

            attempt = TaskAttempt(
                task_id=leaf.id,
                attempt_no=1,
                fence=1,
                dispatch_generation=0,
                state="SUCCEEDED",
            )
            db.add(attempt)
            await db.flush()
            run = AgentRun(
                task_attempt_id=attempt.id,
                agent_kind="PT-010",
                model_snapshot={},
                input_manifest={},
                state="SUCCEEDED",
            )
            db.add(run)
            await db.flush()
            publisher.result_manifest = {"source_runs": [str(run.id)]}
            await db.flush()

            leaf_links = _links((await _relations(db, leaf.id, 20, None)).items)
            assert {(item.id, item.relation) for item in leaf_links} == {
                (sibling.id, "related"),
                (publisher.id, "related"),
                (publisher.id, "downstream"),
            }
            publisher_links = _links((await _relations(db, publisher.id, 20, None)).items)
            assert {(item.id, item.relation) for item in publisher_links} == {
                (leaf.id, "related"),
                (sibling.id, "related"),
                (leaf.id, "upstream"),
            }
            assert (await _relations(db, other_digest.id, 20, None)).items == []
            assert (await _relations(db, timeline.id, 20, None)).items == []
    finally:
        await database.dispose()
