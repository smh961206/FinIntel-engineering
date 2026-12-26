"""PG17 合成巡检，验证即时交接与定期扫描共存，观察不会改变录制。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import func, select

from finintel import notice_live, notices
from finintel.db.models import (
    LiveSession,
    MonitorCursor,
    NoticeObservation,
    Notification,
    Outbox,
    RecordingLease,
    RecordingRun,
    Setting,
    Task,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.notice_inspection import inspect_once, publish_handoff, register_collector
from finintel.notice_live import HANDOFF, VERIFY, LiveAssessment, live_signals
from finintel.notices import sync_notices
from finintel.timeline.progress import read_progress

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


def test_adr302_missing_registration_and_stall_survive_restarts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = f"test.{uuid4()}."
    for name in ("COLLECTOR", "COLLECTOR_WAIT", "HANDOFF", "WATCH"):
        monkeypatch.setattr(notice_live, name, prefix + name)
    monkeypatch.setattr(notices, "HEARTBEAT_KEY", prefix + "heartbeat")
    asyncio.run(_stall_scenario())


async def _stall_scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    first = datetime.now(UTC) - timedelta(minutes=4)
    try:
        creator, _, sid = await create_live(database)
        async with database.session() as db:
            live = await db.get(LiveSession, sid)
            assert live
            collector = NoticeObservation(
                key=notice_live.COLLECTOR, data={"automatic": True}, observed_at=first
            )
            run = RecordingRun(
                id=uuid4(),
                session_id=sid,
                run_no=1,
                fence=1,
                state="RECORDING",
                started_at=first - timedelta(minutes=5),
                process_info={
                    "continuous": True,
                    "media_stall_at": first.isoformat(),
                    "input_last_media_at": (first - timedelta(seconds=20)).isoformat(),
                },
            )
            lease = RecordingLease(
                creator_id=creator,
                account_id=live.account_id,
                session_id=sid,
                owner_id=str(run.id),
                fence=1,
                heartbeat_at=first,
                expires_at=first + timedelta(minutes=5),
            )
            cursor = MonitorCursor(
                account_id=live.account_id,
                kind="live",
                state="LIVE",
                last_success_at=first,
                cursor_data={"session_id": str(sid), "revision": 0},
            )
            db.add_all([collector, run, lease, cursor])
            key = f"recording:{sid}:RECORDING_STALLED"

            async def assess(seconds: int) -> Notification:
                await db.flush()
                now = first + timedelta(seconds=seconds)
                current = LiveAssessment()
                signals = await live_signals(db, now, assessment=current)
                await sync_notices(
                    db,
                    signals,
                    now,
                    unverified_prefixes=current.unverified_prefixes,
                    resolutions=current.resolutions,
                )
                return (
                    await db.scalars(select(Notification).where(Notification.incident_key == key))
                ).one()

            note = await assess(0)
            uid = note.id
            assert note.resolved_at is None
            old = await db.get(NoticeObservation, notice_live.WATCH + str(live.account_id))
            assert old
            # ADR-300 的旧观察行没有停滞起点，升级不能解除或重计。
            old.data = {k: v for k, v in old.data.items() if k != "stalled_since"}
            run.state = "STOPPED"
            run.ended_at = first + timedelta(seconds=4)
            later = RecordingRun(
                id=uuid4(),
                session_id=sid,
                run_no=2,
                fence=2,
                state="STARTING",
                started_at=first + timedelta(seconds=10),
                process_info={},
            )
            lease.fence = 2
            lease.owner_id = str(later.id)
            db.add(later)
            assert (await assess(10)).resolved_at is None
            assert (await assess(65)).resolved_at is None
            # 缺少登记期间仍要保留未解除事件和上次完整核验的时间。
            await db.delete(collector)
            assert (await assess(70)).resolved_at is None
            db.expunge_all()
            assert (await assess(161)).resolved_at is None
            heart = await db.scalar(
                select(Setting.value).where(Setting.key == notices.HEARTBEAT_KEY)
            )
            assert heart
            assert heart["failed_at"] == (first + timedelta(seconds=161)).isoformat()
            assert heart["checked_at"] == (first + timedelta(seconds=65)).isoformat()
            assert await db.scalar(
                select(Notification.id).where(
                    Notification.incident_key == "monitor:collector",
                    Notification.resolved_at.is_(None),
                )
            )
            # 迟到的空快照不可关闭处于未核验范围内的通知。
            await sync_notices(db, [], first + timedelta(seconds=80))
            db.add(
                NoticeObservation(
                    key=notice_live.COLLECTOR,
                    data={"automatic": True},
                    observed_at=first + timedelta(seconds=165),
                )
            )
            resumed = await assess(165)
            assert resumed.id == uid
            assert resumed.revision == resumed.occurrences == 1
            assert resumed.resolved_at is None
            current_run = await db.get(RecordingRun, later.id)
            assert current_run
            current_run.state = "RECORDING"
            current_run.process_info = {
                "input_last_media_at": (first + timedelta(seconds=166)).isoformat()
            }
            healed = await assess(167)
            assert healed.id == uid
            assert healed.resolved_at == first + timedelta(seconds=167)
            assert healed.read_at is None
            assert healed.occurrences == 1
            assert healed.resolution
            assert "收到" in healed.resolution
            await db.rollback()
    finally:
        await database.dispose()


def test_hidden_summary_task_keeps_progress_but_does_not_link_to_history() -> None:
    asyncio.run(_hidden_summary())


async def _hidden_summary() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, sid = await create_live(database)
        async with database.session() as db:
            summary = Task(
                id=uuid4(),
                kind="live.summary",
                state="FAILED",
                content_id=content,
                idempotency_key=str(uuid4()),
                control_reason="PUBLICATION_FAILED",
                input_manifest={"semantic_inputs": {"code": "PT-010", "summary_stage": "detail"}},
            )
            older = Task(
                id=uuid4(),
                kind="live.summary",
                state="SUCCESS",
                content_id=content,
                idempotency_key=str(uuid4()),
                created_at=datetime.now(UTC) - timedelta(hours=1),
            )
            db.add_all([summary, older])
            await db.flush()
            shown = await read_progress(db, sid, content)
            assert shown.task_id == summary.id
            assert shown.summary_state == "FAILED"
            db.add(Setting(key=f"history.deleted.task.{summary.id}", value={}))
            await db.flush()
            hidden = await read_progress(db, sid, content)
            assert hidden.task_id is None
            assert hidden.summary_state == shown.summary_state
            assert hidden.summary_message == shown.summary_message
            assert str(summary.id) not in hidden.model_dump_json()
            await db.rollback()
    finally:
        await database.dispose()
