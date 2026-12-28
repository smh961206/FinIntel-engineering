"""仅在门禁后的临时 PG17 验证直播交付 SQL，全部数据由 fixture 生成。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from live_fixture import create_live

from finintel.db.models import Document, DocumentVersion, LiveSession, Report, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.live_health import stage_health
from finintel.live_read import _page_task_states, session_query, sessions
from finintel.timeline.coverage import Coverage
from finintel.timeline.progress import read_progress
from finintel.timeline.summary_view import LOCAL_CHAPTER_NOTE, published_summary
from finintel.timeline.transcript_final import WORKFLOW

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_live_delivery_recovered_history_current_report_and_new_round() -> None:
    asyncio.run(_exercise())


def test_unverified_citations_do_not_recover_failed_chapter() -> None:
    asyncio.run(_exercise(missing_lines=True))


@pytest.mark.parametrize("fault", ["text", "anchor", "duplicate"])
def test_citation_key_alone_cannot_prove_delivery(fault: str) -> None:
    asyncio.run(_exercise(fault=fault))


async def _exercise(*, missing_lines: bool = False, fault: str = "") -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session = await create_live(database)
        start = datetime.now(UTC) - timedelta(minutes=10)

        def job(offset: int, stage: str, state: str, digest: str = "first") -> Task:
            return Task(
                id=uuid4(),
                content_id=content,
                kind="live.summary",
                state=state,
                created_at=start + timedelta(seconds=offset),
                updated_at=start + timedelta(seconds=offset),
                idempotency_key=str(uuid4()),
                input_manifest={
                    "scope_key": str(session),
                    "semantic_inputs": {
                        "session_id": str(session),
                        "code": "PT-010",
                        "summary_stage": stage,
                        "digest": digest,
                        "base": None,
                    },
                },
            )

        async with database.session() as db:
            failed = job(1, "chapters", "FAILED")
            failed.control_reason = "INVALID_ANALYSIS"
            publisher = job(2, "detail", "PARTIAL_SUCCESS")
            doc = Document(id=uuid4(), kind="report", content_id=content)
            db.add_all([failed, publisher, doc])
            await db.flush()
            anchor = str(uuid4())
            block = {"heading": "主题", "text": "已核验的正文", "anchor_ids": [anchor]}
            view = {
                "session_id": str(session),
                "content_id": str(content),
                "version": "fixture",
                "simulated": False,
                "partial": True,
                "title": "合成报告",
                "brief": block,
                "sections": [block],
                "citations": [
                    {
                        "anchor_id": anchor,
                        "raw_version_id": str(uuid4()),
                        "corrected_version_id": None,
                        "start_ms": 0,
                        "end_ms": 870,
                        "precision": "segment",
                        "raw_text": "已核验的正文",
                        "text": "已核验的正文",
                    }
                ],
                "transcribed_bps": 8700,
                "limitations": [LOCAL_CHAPTER_NOTE],
                "gaps": [],
            }
            ended = start + timedelta(seconds=1)
            coverage = Coverage.model_validate(
                {
                    "session_id": session,
                    "content_id": content,
                    "ended_at": ended,
                    "sealed_at": ended,
                    "duration_ms": 1000,
                    "audio_ms": 1000,
                    "transcribed_ms": 870,
                    "corrected_ms": 0,
                    "audio_bps": 10000,
                    "transcribed_bps": 8700,
                    "corrected_bps": 0,
                    "partial": True,
                    "gaps": [],
                    "lines": [] if missing_lines else view["citations"],
                }
            )
            if fault:
                first = coverage.lines[0]
                if fault == "duplicate":
                    coverage = coverage.model_copy(update={"lines": (first, first)})
                else:
                    changed = first.model_copy(
                        update={"text": "另一份稿"} if fault == "text" else {"anchor_id": uuid4()}
                    )
                    coverage = coverage.model_copy(update={"lines": (changed,)})
            version = DocumentVersion(
                id=uuid4(),
                document_id=doc.id,
                revision=1,
                origin="ai",
                input_hash="first",
                schema_version=WORKFLOW,
                payload={
                    "task_id": str(publisher.id),
                    "partial": True,
                    "simulated": False,
                    "coverage": coverage.model_dump(mode="json"),
                    "view": view,
                },
            )
            db.add(
                Report(
                    document_id=doc.id,
                    content_id=content,
                    kind="live_transcript",
                    report_key=f"{WORKFLOW}:{session}",
                )
            )
            db.add(version)
            await db.flush()
            doc.current_version_id = version.id
            publisher.result_manifest = {"result_version_ids": [str(version.id)]}
            await db.flush()
            page = await sessions(db, session_query().where(LiveSession.id == session))
            await _page_task_states(db, page)
            if missing_lines or fault:
                with pytest.raises(ValueError, match="总结引用与冻结逐字稿不匹配"):
                    published_summary(version.payload)
                assert page[0].ai_state == "FAILED"
                await db.rollback()
                return
            assert published_summary(version.payload).task_id == publisher.id
            assert page[0].ai_state == "SUCCESS"
            (stage,) = page[0].reading_stages
            assert stage.kind == "live.summary"
            assert stage.state == "RECOVERED"
            assert stage.has_report
            (health,) = await stage_health(db, content)
            assert health.state == "SUCCESS"
            assert health.failures == 1
            assert health.unrecovered_failures == 0
            assert not health.issues
            progress = await read_progress(db, session, content)
            assert progress.summary_state == "READY"
            assert LOCAL_CHAPTER_NOTE in progress.summary_message
            assert progress.task_id == publisher.id
            assert not db.dirty
            await db.refresh(publisher)
            assert publisher.state == "PARTIAL_SUCCESS"
            assert failed.state == "FAILED"

            # 新一轮没有对应正式稿，不可借用上一版。另一页成功也不能抵消失败。
            broken = job(3, "chapters", "FAILED", "next")
            other = job(4, "overview", "SUCCESS", "next")
            db.add_all([broken, other])
            await db.flush()
            await _page_task_states(db, page)
            assert page[0].ai_state == "FAILED"
            progress = await read_progress(db, session, content)
            assert progress.summary_state == "FAILED"
            assert progress.task_id == broken.id
            hold = job(5, "detail", "RETRY_WAITING", "next")
            hold.control_reason = "unknown_external_side_effect"
            db.add(hold)
            await db.flush()
            progress = await read_progress(db, session, content)
            assert progress.summary_state == "WAITING"
            assert progress.summary_wait_reason == "RECONCILE"
            assert progress.task_id == hold.id
            assert not db.dirty
            await db.rollback()
    finally:
        await database.dispose()
