"""仅限 --progress-perf 新建的临时 PG17，固定任务与报告规模，不连接业务库。"""

import asyncio
import os
from datetime import UTC, datetime
from statistics import median
from time import perf_counter
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from live_fixture import create_live
from sqlalchemy import delete, event, insert, text, update
from test_live_progress_reuse_pg import _job, _publish

from finintel.db.models import Document, LiveSession, Setting, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.live_read import build_live_router

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("M004_PROGRESS_PERF") != "1", reason="单独运行隔离性能专项"),
]


@pytest.mark.parametrize("pieces", [1600, 2500, 5000])
def test_long_progress(pieces: int) -> None:
    asyncio.run(_benchmark(pieces))


async def _benchmark(pieces: int) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, sid = await create_live(database)
        summary = _job(content, sid)
        async with database.session_factory.begin() as db:
            live = await db.get_one(LiveSession, sid)
            live.state = "CLOSED"
            live.ended_at = datetime.now(UTC)
            live.platform_state = "OFFLINE"
            db.add(summary)
            await db.execute(
                insert(Task),
                [
                    dict(
                        kind=kind, state="SUCCESS", content_id=content, idempotency_key=str(uuid4())
                    )
                    for kind in ("live_segment.asr", "live_segment.correct")
                    for _ in range(pieces)
                ],
            )
        await _publish(database, sid, content, summary.id, line_count=pieces)

        async def authorized() -> None:
            pass

        router = build_live_router(database, authorized)
        get_live = next(
            r.endpoint for r in router.routes if isinstance(r, APIRoute) and r.name == "get_live"
        )
        active = peak = reads = 0

        @event.listens_for(database.engine.sync_engine, "before_cursor_execute")
        def before(_conn: object, _cursor: object, statement: str, *_: object) -> None:
            nonlocal reads
            if "stage_content" in statement and "control_reason" in statement:
                reads += 1

        @event.listens_for(database.engine.sync_engine, "checkout")
        def checkout(*_: object) -> None:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)

        @event.listens_for(database.engine.sync_engine, "checkin")
        def checkin(*_: object) -> None:
            nonlocal active
            active -= 1

        async def measure() -> float:
            start = perf_counter()
            result = await get_live(sid, include_processing=True)
            ms = (perf_counter() - start) * 1000
            assert result.id == sid
            assert result.processing is not None
            assert (
                sum(s.counts.completed for s in result.stage_health if s.counts) == 2 * pieces + 1
            )
            return round(ms, 2)

        async with database.session() as db:
            original_jit = await db.scalar(text("SHOW jit"))
        serial = [await measure() for _ in range(5)]
        warm = await get_live(sid)
        assert warm.processing
        assert warm.analysis_progress
        assert warm.analysis_progress.summary_state == "READY"
        assert warm.stage_health[0].counts
        warm.stage_health[0].counts.completed = 0
        assert reads == 1
        burst = await asyncio.gather(*(measure() for _ in range(6)))
        print(
            f"合成 {2 * pieces + 1} 任务、{pieces} 条报告引用。串行毫秒",
            serial,
            "中位",
            median(serial),
            "六请求毫秒",
            burst,
            "连接峰值",
            peak,
        )
        assert active == 0
        assert peak == 1
        async with database.session() as db:
            assert await db.scalar(text("SHOW jit")) == original_jit
        assert median(serial) < 1000
        assert max(burst) < 1000
        assert reads == 1
        if pieces == 1600:
            key = "history.deleted.task." + str(summary.id)
            async with database.session_factory.begin() as writer:
                writer.add(Setting(key=key, value={}))
            hidden = await get_live(sid, include_processing=True)
            assert hidden.analysis_progress
            assert hidden.analysis_progress.task_id is None
            assert reads == 2
            async with database.session_factory.begin() as writer:
                await writer.execute(delete(Setting).where(Setting.key == key))
            restored = await get_live(sid)
            assert restored.analysis_progress
            assert restored.analysis_progress.task_id == summary.id
            assert reads == 3
            # 只切走版本指针，任务数与版本号不变，也必须重读交付。
            async with database.session_factory.begin() as writer:
                await writer.execute(
                    update(Document)
                    .where(Document.content_id == content, Document.kind == "report")
                    .values(current_version_id=None)
                )
            invalid = await get_live(sid, include_processing=True)
            assert invalid.analysis_progress
            assert invalid.analysis_progress.summary_state != "READY"
            assert reads == 4
            async with database.session_factory.begin() as writer:
                await writer.execute(
                    update(Task).where(Task.id == summary.id).values(state="FAILED")
                )
            failed = await get_live(sid)
            assert failed.ai_state == "FAILED"
            assert failed.processing is None
            assert reads == 5
    finally:
        await database.dispose()
