"""PG17 合成巡检，验证即时交接与定期扫描共存，观察不会改变录制。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import func, select

from finintel.db.models import (
    LiveSession,
    MonitorCursor,
    NoticeObservation,
    Notification,
    Outbox,
    RecordingRun,
    Task,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.notice_inspection import inspect_once, publish_handoff, register_collector
from finintel.notice_live import HANDOFF, VERIFY, live_signals

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时PG17"),
]


def test_observations_are_isolated_and_no_recording_or_billing_effects() -> None:
    asyncio.run(_exercise())


async def _exercise() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))

    async def counts() -> list[int]:
        async with database.session() as db:
            return [
                (await db.scalar(select(func.count()).select_from(model))) or 0
                for model in (RecordingRun, Task, Outbox, UsageReservation)
            ]

    try:
        await register_collector(database, True)
        before = await counts()
        now = datetime.now(UTC)
        await publish_handoff(database, (now, "pending", True))
        await publish_handoff(database, (now, "claimed", True))
        await publish_handoff(database, (now, "pending", True))
        await inspect_once(database)
        async with database.session() as db:
            note = (
                await db.scalars(
                    select(Notification).where(
                        Notification.incident_key == VERIFY, Notification.resolved_at.is_(None)
                    )
                )
            ).one()
            assert note.occurrences == 2
            assert "已领取" in note.title
            saved = await db.get(NoticeObservation, HANDOFF)
            assert saved
            assert saved.data["phase"] == "claimed"
        assert before == await counts()
        _, _, sid = await create_live(database)
        async with database.session() as db, db.begin():
            session = await db.get(LiveSession, sid)
            assert session
            db.add(
                MonitorCursor(
                    account_id=session.account_id,
                    kind="live",
                    state="LIVE",
                    last_success_at=now,
                    cursor_data={"session_id": str(sid), "revision": 0},
                )
            )
            await db.flush()

            def missing(items: list[str]) -> bool:
                return "RECORDING_MISSING" in items

            assert not missing([a.reason for a in await live_signals(db, now)])
            await db.flush()
            late = now + timedelta(seconds=60)
            assert missing([a.reason for a in await live_signals(db, late)])
            run = RecordingRun(
                id=uuid4(),
                session_id=sid,
                run_no=1,
                state="RECORDING",
                fence=1,
                started_at=now,
                process_info={"continuous": True, "input_first_media_at": now.isoformat()},
            )
            db.add(run)
            await db.flush()
            alerts = [a.reason for a in await live_signals(db, late)]
            assert not missing(alerts)
            assert "RECORDING_LEASE" in alerts
            run.process_info = {"manual_stop": True}
            await db.flush()
            assert not any(a.reason.startswith("RECORDING") for a in await live_signals(db, late))
            await db.rollback()
        assert before == await counts()
    finally:
        await database.dispose()
