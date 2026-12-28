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
from sqlalchemy import event, insert
from test_live_progress_reuse_pg import _job, _publish

from finintel.db.models import LiveSession, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.live_read import build_live_router

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("M004_PROGRESS_PERF") != "1", reason="单独运行隔离性能专项"),
]


def test_long_progress() -> None:
    asyncio.run(_benchmark())


async def _benchmark() -> None:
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
                    for _ in range(1600)
                ],
            )
        await _publish(database, sid, content, summary.id, line_count=1600)

        async def authorized() -> None:
            pass

        router = build_live_router(database, authorized)
        get_live = next(
            r.endpoint for r in router.routes if isinstance(r, APIRoute) and r.name == "get_live"
        )
        active = peak = 0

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
            assert sum(s.counts.completed for s in result.stage_health if s.counts) == 3201
            return round(ms, 2)

        serial = [await measure() for _ in range(5)]
        burst = await asyncio.gather(*(measure() for _ in range(6)))
        print(
            "合成 3201 任务、1600 条报告引用。串行毫秒",
            serial,
            "中位",
            median(serial),
            "六请求毫秒",
            burst,
            "连接峰值",
            peak,
        )
        assert active == 0
        assert 1 <= peak <= 2
        assert median(serial) < 1000
    finally:
        await database.dispose()
