"""隔离 PG17，同场分片跨阶段追溯。"""

import asyncio
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_coverage_db import seed_ended

from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    Setting,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.retirement import LIVE_DELETE_PREFIX
from finintel.runtime.errors import InvalidTaskInput, TaskNotFound
from finintel.runtime.task_trace import read_task_trace
from finintel.runtime.trace_models import TaskSliceItem, TaskTracePage

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要隔离 PG17"),
]


def test_slice_trace() -> None:
    asyncio.run(scenario())


async def scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(
            database, tuple((i * 1000, (i + 1) * 1000, "样本") for i in range(7))
        )
        other = await seed_ended(database)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            another = await db.get(LiveSession, other)
            assert live
            assert another
            content = live.content_id
            line, raw, anchor = (
                await db.execute(
                    select(TranscriptSegment, Document.current_version_id, SourceAnchor.id)
                    .join(Document, Document.id == TranscriptSegment.raw_document_id)
                    .join(
                        SourceAnchor, SourceAnchor.source_version_id == Document.current_version_id
                    )
                    .where(
                        TranscriptSegment.content_id == content, TranscriptSegment.sequence_no == 6
                    )
                )
            ).one()
            assert raw

            async def version(kind: str) -> DocumentVersion:
                doc = Document(content_id=content, kind=kind)
                db.add(doc)
                await db.flush()
                result = DocumentVersion(
                    document_id=doc.id,
                    revision=1,
                    origin="ai",
                    schema_version="test",
                    input_hash="a" * 64,
                )
                db.add(result)
                await db.flush()
                doc.current_version_id = result.id
                return result

            def task(
                kind: str, inputs: dict[str, object], *versions: UUID, owner: UUID = content
            ) -> UUID:
                key = uuid4()
                db.add(
                    Task(
                        id=key,
                        content_id=owner,
                        kind=kind,
                        state="QUEUED",
                        idempotency_key=str(key),
                        input_manifest={"semantic_inputs": inputs},
                        result_manifest={"result_version_ids": [str(v) for v in versions]},
                    )
                )
                return key

            corrected = await version("transcript")
            line.corrected_document_id = corrected.document_id
            # 当前人工稿不替换历史任务真正使用的旧版。
            human = DocumentVersion(
                document_id=corrected.document_id,
                revision=2,
                parent_version_id=corrected.id,
                origin="human",
                schema_version="test",
                input_hash="b" * 64,
            )
            db.add(human)
            await db.flush()
            doc = await db.get(Document, corrected.document_id)
            assert doc
            doc.current_version_id = human.id
            neighbor = await version("transcript")
            report = await version("report")
            db.add(
                VersionInput(
                    version_id=neighbor.id, input_version_id=corrected.id, role="reading_source"
                )
            )
            db.add(VersionCitation(version_id=report.id, anchor_id=anchor, position=0))
            db.add(
                VersionInput(version_id=report.id, input_version_id=corrected.id, role="corrected")
            )
            asr = task("live_segment.asr", {"sequence_no": 6}, raw)
            zero = task("live_segment.asr", {"sequence_no": 0})
            task("live_segment.asr", {"sequence_no": 6}, owner=another.content_id)
            wrong_part = task("live_segment.asr", {"sequence_no": 6, "part_no": 2})
            hidden = task("live_segment.asr", {"sequence_no": 6})
            db.add(Setting(key="history.deleted.task." + str(hidden), value={}))
            correction = task(
                "live_segment.correct",
                {"segment_id": str(line.id), "raw_version_id": str(raw)},
                corrected.id,
            )
            layout = task("transcript.reading_layout", {"part_no": 1, "window": 1})
            context = task("transcript.reading_layout", {"part_no": 1, "window": 0}, neighbor.id)
            task("transcript.reading_layout", {"part_no": 1, "window": 0})
            task("transcript.reading_layout", {"part_no": 2, "window": 1}, neighbor.id)
            topic = task("live.analysis", {"code": "PT-003", "session_id": str(session)})
            summary = task("live.summary", {"code": "PT-010"}, report.id)
            task("live.summary", {"code": "PT-010", "session_id": str(other)}, report.id)
            task("live.summary", {"code": "PT-010"})
            task("live.analysis", {"code": "PT-004"}, report.id)
            task("prompt.test.summary", {}, report.id)
            await db.flush()
            attempt = TaskAttempt(
                task_id=topic, dispatch_generation=0, attempt_no=1, fence=1, state="SUCCEEDED"
            )
            db.add(attempt)
            await db.flush()
            for _ in range(2):
                db.add(
                    AgentRun(
                        task_attempt_id=attempt.id,
                        agent_kind="PT-003",
                        model_snapshot={},
                        compiled_prompt="不应透出",
                        state="VALIDATED",
                        input_manifest={"input_version_ids": [str(corrected.id), "坏编号"]},
                    )
                )

        async def read(source: UUID, cursor: str | None = None) -> TaskTracePage:
            return await read_task_trace(database, source, "slice", 2, cursor)

        first = await read(asr)
        assert first.slice_scope
        assert first.slice_scope.sequence == 6
        assert first.slice_scope.live_session_id == session
        assert first.total_count == 6
        assert first.next_cursor
        with pytest.raises(InvalidTaskInput):
            await read(correction, first.next_cursor)
        with pytest.raises(InvalidTaskInput):
            await read(summary)
        with pytest.raises(InvalidTaskInput):
            await read(wrong_part)
        empty = await read(asr, f"{asr}|4|{summary}")
        assert empty.total_count == 6
        assert empty.items == []
        assert empty.next_cursor is None
        second = await read(asr, first.next_cursor)
        assert second.next_cursor
        last = await read(asr, second.next_cursor)
        assert last.next_cursor is None
        items = {
            x.id: x
            for page in (first, second, last)
            for x in page.items
            if isinstance(x, TaskSliceItem)
        }
        assert list(items)[:2] == [asr, correction]
        assert set(items) == {asr, correction, layout, context, topic, summary}
        assert items[layout].match == "window"
        assert not items[layout].versions
        assert items[context].match == "neighbor"
        assert items[topic].stage == "live.topics"
        assert [v.id for v in items[topic].versions] == [corrected.id]
        assert items[summary].match == "citation"
        assert {(v.role, v.id) for v in items[summary].versions} == {
            ("citation", raw),
            ("input", corrected.id),
        }
        assert (await read(correction)).total_count == 6
        assert (await read(zero)).total_count == 3
        async with database.session_factory.begin() as db:
            db.add(Setting(key=LIVE_DELETE_PREFIX + str(session), value={}))
        with pytest.raises(TaskNotFound):
            await read(asr, first.next_cursor)
    finally:
        await database.dispose()
