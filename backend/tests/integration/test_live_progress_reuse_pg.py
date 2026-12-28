"""仅供门禁后的临时 PG17 串行执行，用两个连接验证读快照和新发布。"""

import asyncio
import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import event

from finintel.db.models import Document, DocumentVersion, Report, Task
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database, DatabaseSettings
from finintel.live_health import stage_overview
from finintel.timeline.coverage import Line, summarize
from finintel.timeline.progress import SummarySnapshot, _summary_task, read_progress
from finintel.timeline.summary_view import LiveTranscriptSummary, SummaryBlock, published_summary
from finintel.timeline.transcript_final import WORKFLOW

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def _job(content: UUID, session: UUID) -> Task:
    return Task(
        id=uuid4(),
        kind="live.summary",
        content_id=content,
        state="PARTIAL_SUCCESS",
        revision=1,
        idempotency_key=str(uuid4()),
        input_manifest={
            "semantic_inputs": {
                "session_id": str(session),
                "code": "PT-010",
                "digest": "same",
                "summary_stage": "detail",
            }
        },
    )


async def _publish(
    database: Database, session: UUID, content: UUID, task: UUID, *, line_count: int = 1
) -> None:
    now = datetime.now(UTC)
    lines = [
        Line(
            anchor_id=uuid4(),
            raw_version_id=uuid4(),
            corrected_version_id=uuid4(),
            start_ms=i * 1000,
            end_ms=(i + 1) * 1000,
            precision="SEGMENT",
            raw_text="合成原稿",
            text="合成校对",
        )
        for i in range(line_count)
    ]
    frozen = summarize(
        session_id=session,
        content_id=content,
        ended_at=now,
        sealed_at=now,
        extent=line_count * 1000,
        audio=[(0, line_count * 1000)],
        lines=lines,
        gaps=[],
    )
    block = SummaryBlock(heading="合成主题", text="合成内容", anchor_ids=(lines[0].anchor_id,))
    view = LiveTranscriptSummary(
        session_id=session,
        content_id=content,
        task_id=task,
        version="fixture",
        partial=False,
        simulated=False,
        title="合成报告",
        brief=block,
        sections=(block,),
        citations=tuple(lines),
        gaps=frozen.gaps,
        transcribed_bps=frozen.transcribed_bps,
        limitations=(),
    )
    doc = Document(id=uuid4(), kind="report", content_id=content)
    version = DocumentVersion(
        id=uuid4(),
        document_id=doc.id,
        revision=1,
        origin="ai",
        schema_version=WORKFLOW,
        input_hash="same",
        payload={
            "task_id": str(task),
            "simulated": False,
            "view": view.model_dump(mode="json"),
            "coverage": frozen.model_dump(mode="json"),
        },
    )
    assert published_summary(version.payload).task_id == task
    async with database.session_factory.begin() as writer:
        owner = await writer.get(Task, task)
        assert owner is not None
        writer.add(doc)
        await writer.flush()
        writer.add_all(
            [
                version,
                Report(
                    content_id=content,
                    document_id=doc.id,
                    kind="live_transcript",
                    report_key=f"{WORKFLOW}:{session}",
                ),
            ]
        )
        await writer.flush()
        doc.current_version_id = version.id
        owner.revision += 1
        owner.result_manifest = {"result_version_ids": [str(version.id)]}


def test_one_request_sees_one_revision_until_next_snapshot() -> None:
    asyncio.run(_exercise())


async def _exercise() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session = await create_live(database)
        _, other_content, other_session = await create_live(database)
        original = _job(content, session)
        other = _job(other_content, other_session)
        async with database.session_factory.begin() as setup:
            setup.add_all([original, other])
        # 监听当前读取连接，排除另一连接的写入，只计条数，不留 SQL 和参数。
        calls: list[int] = []

        def count(_conn: object, _cursor: object, sql: str, *_: object) -> None:
            calls.append(sql.count("FROM finintel.tasks AS delivery_owner"))

        async with database.session() as reader:
            await page_snapshot(reader)
            connection = (await reader.connection()).sync_connection
            event.listen(connection, "before_cursor_execute", count)
            try:
                states: dict[UUID, tuple[int, str]] = {}
                await stage_overview(reader, content, summary_states=states)
                assert states == {original.id: (1, "PARTIAL_SUCCESS")}
                tx = reader.get_transaction()
                assert tx is not None
                prior = SummarySnapshot(session, content, tx, states)
                await _publish(database, session, content, original.id)
                before = await _summary_task(reader, content, session=session, snapshot=prior)
                assert before == (original.id, "FAILED", None, "detail")
                assert calls == [1, 0, 0]
            finally:
                event.remove(connection, "before_cursor_execute", count)

        async with database.session() as fresh:
            await page_snapshot(fresh)
            after = await read_progress(fresh, session, content, snapshot=prior)
            assert (after.task_id, after.summary_state) == (original.id, "READY")
            current: dict[UUID, tuple[int, str]] = {}
            await stage_overview(fresh, content, summary_states=current)
            assert current == {original.id: (2, "SUCCESS")}
            tx = fresh.get_transaction()
            assert tx is not None
            new = SummarySnapshot(session, content, tx, current)
            unrelated = await _summary_task(
                fresh, other_content, session=other_session, snapshot=new
            )
            assert unrelated == (other.id, "FAILED", None, "detail")
            assert not fresh.dirty
    finally:
        await database.dispose()
