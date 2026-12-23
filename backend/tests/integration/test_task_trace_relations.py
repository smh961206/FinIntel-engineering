"""冻结版本输入决定文字处理任务的业务关联，包含没有 AgentRun 的本地直通版本。"""

import asyncio
import os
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

            asr, correction, reading, local_noop = (
                await task("live_segment.asr"),
                await task("live_segment.correct"),
                await task("transcript.reading_layout"),
                await task("live_segment.correct"),
            )
            runs = {}
            for owner, kind in ((asr, "asr"), (correction, "PT-025"), (reading, "PT-026")):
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

            raw_doc, corrected_doc, reading_doc, noop_doc = (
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
                ]
            )
            await db.flush()
            raw, corrected, layout, noop = uuid4(), uuid4(), uuid4(), uuid4()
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
                ]
            )
            for owner, result in ((asr, raw), (correction, corrected), (reading, layout)):
                owner.result_manifest = {"result_version_ids": [str(result)]}
            local_noop.result_manifest = {"result_version_ids": [str(noop)]}
            await db.flush()

            correction_links = (await _relations(db, correction.id, 10, None)).items
            assert {(item.id, item.relation, item.business_role) for item in correction_links} == {
                (asr.id, "upstream", "source_transcript"),
                (reading.id, "downstream", "reading_layout"),
            }
            asr_links = (await _relations(db, asr.id, 10, None)).items
            assert {(item.id, item.business_role) for item in asr_links} == {
                (correction.id, "correction"),
                (local_noop.id, "correction"),
            }
            reading_links = (await _relations(db, reading.id, 10, None)).items
            assert {(item.id, item.business_role) for item in reading_links} == {
                (correction.id, "source_corrections"),
                (local_noop.id, "source_corrections"),
            }
            noop_links = (await _relations(db, local_noop.id, 10, None)).items
            assert {(item.id, item.relation, item.business_role) for item in noop_links} == {
                (asr.id, "upstream", "source_transcript"),
                (reading.id, "downstream", "reading_layout"),
            }
    finally:
        await database.dispose()
