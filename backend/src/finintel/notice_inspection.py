"""后台巡检与本人验证的异步观察入口，独立于业务事务及运行期心跳。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.handoff import VerificationStep
from finintel.db.models import Creator, NoticeObservation, PlatformAccount
from finintel.db.session import Database
from finintel.heartbeat import measure_activity
from finintel.notice_archive import archive_signals
from finintel.notice_editorial import editorial_signals
from finintel.notice_live import (
    COLLECTOR,
    HANDOFF,
    LiveAssessment,
    inspect_handoff,
    live_signals,
    stamp,
    verification,
)
from finintel.notice_storage import MediaSpaceProbe, Space, storage_signals
from finintel.notices import mark_inspection_failed, sync_notices

logger = logging.getLogger(__name__)


async def retry_snapshot(action: Callable[[], Awaitable[None]]) -> None:
    """并发写入时废弃旧快照，绝不单独重试 SSE 或某一项通知写入。"""
    for attempt in range(3):
        try:
            await action()
            return
        except DBAPIError as exc:
            if (
                getattr(exc.orig, "sqlstate", None) not in {"40001", "40P01", "55P03"}
                or attempt == 2
            ):
                raise
            await asyncio.sleep(0.1 * (attempt + 1))


@asynccontextmanager
async def inspection(database: Database) -> AsyncIterator[tuple[AsyncSession, datetime]]:
    async with asyncio.timeout(6), database.session_factory.begin() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        await db.execute(text("SET LOCAL lock_timeout='500ms'"))
        await db.execute(text("SET LOCAL statement_timeout='2500ms'"))
        # 只串行化本功能，不持有直播会话锁，不阻塞录制或业务建单。
        await db.execute(text("SELECT pg_advisory_xact_lock(109, 300)"))
        now = await db.scalar(select(func.clock_timestamp()))
        assert now is not None
        yield db, now


async def inspect_once(database: Database, space: Space | None) -> None:
    from finintel.notice_pipeline import pipeline_signals

    async with inspection(database) as (db, now):
        assessment = LiveAssessment()
        signals = await live_signals(db, now, assessment=assessment)
        signals.extend(storage_signals(space, assessment))
        signals.extend(await archive_signals(db, now, assessment))
        signals.extend(await pipeline_signals(db, now))
        signals.extend(await editorial_signals(db, now))
        await sync_notices(
            db,
            signals,
            now,
            unverified_prefixes=assessment.unverified_prefixes,
            resolutions=assessment.resolutions,
        )


async def patrol(database: Database, probe: MediaSpaceProbe) -> None:
    failures = 0
    while True:
        started = datetime.now(UTC)
        try:
            with measure_activity("inspection"):
                space = await probe.read()
                await retry_snapshot(partial(inspect_once, database, space))
                failures = 0
        except Exception as exc:
            # 只降低失败的全库巡检重试频率。采集、续租、健康心跳和实时信号独立执行。
            failures = min(2, failures + 1)
            logger.warning("业务巡检未完成 error=%s", type(exc).__name__)
            try:
                async with asyncio.timeout(2), database.session_factory.begin() as db:
                    await mark_inspection_failed(db, started)
            except Exception as failure:
                logger.warning("业务巡检状态暂不可用 error=%s", type(failure).__name__)
        await asyncio.sleep(10 * (1 + failures))


async def publish_handoff(database: Database, step: VerificationStep) -> None:
    """即时信号只触及抖音验证，不能清除其他故障，也不伪造完整巡检成功。"""
    opened, phase, identity = step
    async with inspection(database) as (db, now):
        saved = await db.get(NoticeObservation, HANDOFF)
        previous = stamp(saved.data["opened"]) if saved else None
        if saved is not None and previous is not None and previous > opened:
            return
        if saved and previous == opened:
            order = {"pending": 0, "claimed": 1, "checking": 2, "incomplete": 2}
            if saved.data["phase"] == "resolved" or order[saved.data["phase"]] >= order[phase]:
                return
            scope = saved.data["scope"]
        else:
            accounts = await db.execute(
                select(PlatformAccount.id, PlatformAccount.room_binding_revision)
                .join(Creator, Creator.id == PlatformAccount.creator_id)
                .where(
                    PlatformAccount.platform == "douyin",
                    PlatformAccount.live_enabled,
                    PlatformAccount.archived_at.is_(None),
                    Creator.active,
                    Creator.archived_at.is_(None),
                )
            )
            scope = [[str(key), revision] for key, revision in accounts]
        data = {
            **(saved.data if saved and previous == opened else {}),
            "opened": opened.isoformat(),
            "phase": phase,
            "scope": scope,
            "identity": identity,
            "event": phase,
        }
        # 异步交接消息可能落后于最新身份结果，不能将明确失效降回「正在复核」。
        data, alert = await inspect_handoff(db, data, now)
        if not saved:
            db.add(NoticeObservation(key=HANDOFF, data=data, observed_at=now))
        else:
            saved.data = data
            saved.observed_at = now
        await sync_notices(
            db, [alert or verification(phase, opened, phase, 0)], now, prefix="auth:douyin:verify"
        )


async def register_collector(database: Database, automatic: bool) -> None:
    async with asyncio.timeout(2), database.session_factory.begin() as db:
        record = insert(NoticeObservation).values(
            key=COLLECTOR, data={"automatic": automatic}, observed_at=func.clock_timestamp()
        )
        await db.execute(
            record.on_conflict_do_update(
                index_elements=[NoticeObservation.key],
                set_={"data": record.excluded.data, "observed_at": record.excluded.observed_at},
            )
        )


async def observe_collector(
    database: Database,
    queue: asyncio.Queue[VerificationStep],
    *,
    automatic: bool,
) -> None:
    heartbeat = 0.0
    loop = asyncio.get_running_loop()
    pending = None
    while True:
        try:
            if loop.time() >= heartbeat:
                heartbeat = loop.time() + 25
                await register_collector(database, automatic)
            if pending is None:
                try:
                    pending = await asyncio.wait_for(queue.get(), max(0.1, heartbeat - loop.time()))
                except TimeoutError:
                    continue
            await publish_handoff(database, pending)
            pending = None
        except Exception as exc:
            logger.warning("采集观察暂不可用 error=%s", type(exc).__name__)
            await asyncio.sleep(1)
