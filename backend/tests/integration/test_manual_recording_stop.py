"""本地合成 FLV，经过实际 FFmpeg 和 PG 租约，不接触平台。"""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_bili_start import _flv

from finintel.collection.accounts import change_live
from finintel.collection.after_live import tracked
from finintel.collection.creator_query import account_views
from finintel.collection.live_control import release_monitor, request_stop
from finintel.collection.rooms import Observation
from finintel.db.models import (
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    RecordingRun,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.bili import BiliBinding, BiliPoll
from finintel.recording.lease import LeaseConflict, PgLeaseStore, Ticket
from finintel.recording.preflight import ManualStop, _target
from finintel.recording.session import Session
from finintel.recording.supervisor import FeedGuard, RecorderSupervisor, TrialStream

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("offline", [False, True])
def test_manual_stop(tmp_path: Path, offline: bool) -> None:
    asyncio.run(exercise(tmp_path, _flv(12), offline))


async def exercise(root: Path, source: bytes, offline: bool) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, sid = await create_live(database)
        store = PgLeaseStore(database)
        async with database.session() as db:
            account = (
                await db.scalars(
                    select(PlatformAccount).where(PlatformAccount.creator_id == creator)
                )
            ).one()
        now = datetime.now(UTC)
        poll = BiliPoll(
            now,
            Observation("LIVE", binding="123"),
            binding=BiliBinding(
                account.id, creator, account.external_uid, "123", account.room_binding_revision
            ),
        )
        ticket: Ticket

        async def guard() -> None:
            await _target(database, ticket, poll, feeding=True)

        async def prepare(active: Ticket) -> FeedGuard:
            nonlocal ticket
            ticket = active
            return guard

        async def chunks() -> AsyncIterator[bytes]:
            yield source
            async with database.session_factory.begin() as db:
                if offline:
                    current = await db.get(PlatformAccount, account.id)
                    assert current
                    cursor = MonitorCursor(
                        account_id=account.id,
                        kind="live",
                        state="OFFLINE",
                        last_success_at=datetime.now(UTC),
                        cursor_data={
                            "session_id": str(sid),
                            "revision": current.room_binding_revision + 1,
                        },
                    )
                    db.add(cursor)
                    await db.flush()
                    # 旧绑定的未开播结果不能跳过正在录制的确认。
                    assert (await account_views(db, [current]))[0].recording_session_id == sid
                    with pytest.raises(ValueError, match="正在录制"):
                        await release_monitor(db, creator)
                    cursor.cursor_data = {
                        **cursor.cursor_data,
                        "revision": current.room_binding_revision,
                    }
                    await db.flush()
                    assert (await account_views(db, [current]))[0].recording_session_id is None
                    assert await tracked(db, creator)
                    await release_monitor(db, creator, account.id, preview=True)
                    run = await db.get(RecordingRun, ticket.run_id)
                    assert run
                    assert not run.process_info.get("manual_stop")
                    with pytest.raises(ValueError, match="等待下播确认"):
                        await change_live(db, creator, None)
                    assert current.live_enabled
                    assert not run.process_info.get("manual_stop")
                    # 旧的其他管理入口仍保留明确中断跟踪语义。
                    await release_monitor(db, creator)
                    await change_live(db, creator, None)
                    assert not (await account_views(db, [current]))[0].live_enabled
                    assert run.state == "STOPPING"
                    assert run.ended_at is None
                else:
                    assert (await request_stop(db, sid)).state == "STOPPING"
                    with pytest.raises(ValueError, match="封存"):
                        await release_monitor(db, creator)
            await store.update(ticket, {"media_started": True})
            with pytest.raises(ManualStop):
                await guard()

        await RecorderSupervisor(root, store).capture(
            Session(sid, now),
            creator,
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        async with database.session_factory.begin() as db:
            assert (await request_stop(db, sid)).state == "STOPPED"
            assert await db.scalar(
                select(MediaSegment.id).where(MediaSegment.run_id == ticket.run_id)
            )
            run = await db.get(RecordingRun, ticket.run_id)
            assert run
            assert run.process_info["manual_stop"]
            assert run.ended_at
            live = await db.get(LiveSession, sid)
            assert live
            if offline:
                assert live.state == "INTERRUPTED"
                assert live.platform_state == "UNKNOWN"
                return
            assert live.state == "ACTIVE"
            assert live.platform_state == "LIVE"
            current = await db.get(PlatformAccount, account.id)
            assert current
            assert current.live_enabled
        with pytest.raises(LeaseConflict, match="用户已停止"):
            await store.acquire(creator, sid, {"synthetic": False})
        async with database.session_factory.begin() as db:
            await release_monitor(db, creator)
            interrupted = await db.get(LiveSession, sid)
            assert interrupted
            assert interrupted.state == "INTERRUPTED"
    finally:
        await database.dispose()


@pytest.mark.parametrize("state", ["SUSPECT_END", "FINALIZING"])
def test_platform_switch_waits_for_natural_close(state: str) -> None:
    asyncio.run(_platform_switch_waits_for_natural_close(state))


async def _platform_switch_waits_for_natural_close(state: str) -> None:
    from uuid import uuid4

    from finintel.collection.after_live import apply_after_live, configure
    from finintel.collection.creator_api import detail
    from finintel.collection.creator_models import AfterLive
    from finintel.db.models import Creator

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, sid = await create_live(database)
        async with database.session_factory.begin() as db:
            owner = await db.get(Creator, creator, with_for_update=True)
            live = await db.get(LiveSession, sid)
            assert owner
            assert live
            source = await db.get(PlatformAccount, live.account_id)
            assert source
            target = PlatformAccount(
                id=uuid4(), creator_id=creator, platform="douyin", external_uid=str(uuid4())
            )
            db.add(target)
            live.state = state
            live.platform_state = "OFFLINE"
            await db.flush()
            view = await detail(db, creator)
            assert view.closing_session_id == sid
            assert view.active_session_id == sid
            for requested in (None, target.id):
                with pytest.raises(ValueError, match="等待下播确认"):
                    await change_live(db, creator, requested)
                assert source.live_enabled
                assert not target.live_enabled
                assert live.state == state
            await configure(
                db, owner, AfterLive(session_id=sid, action="switch", target_id=target.id)
            )
            assert not await apply_after_live(db, owner, source, live)
            assert source.live_enabled
            live.state = "CLOSED"
            live.ended_at = datetime.now(UTC)
            await db.flush()
            assert await apply_after_live(db, owner, source, live)
            await db.flush()
            assert not (await account_views(db, [source]))[0].live_enabled
            assert target.live_enabled
            assert (await detail(db, creator)).closing_session_id is None
            assert not await apply_after_live(db, owner, source, live)
    finally:
        await database.dispose()


def test_creator_delete_checks() -> None:
    asyncio.run(_creator_delete_checks())


async def _creator_delete_checks() -> None:
    from datetime import timedelta
    from uuid import uuid4

    import httpx
    from fastapi import FastAPI

    from finintel.collection.creator_api import build_creator_router
    from finintel.db.models import Content, Publication, RecordingLease, Task, TaskDependency

    async def allow() -> None:
        pass

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, sid = await create_live(database)
        other, child = uuid4(), uuid4()
        async with database.session() as db, db.begin():
            live = await db.get(LiveSession, sid)
            assert live
            aid = live.account_id
            db.add(
                PlatformAccount(
                    id=other, creator_id=creator, platform="douyin", external_uid=str(other)
                )
            )
        app = FastAPI()
        app.include_router(
            build_creator_router(
                database, lambda _: "fake", require_session=allow, require_csrf=allow
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as client:
            profile = f"/creators/{creator}"
            accounts = profile + "/accounts"
            account = f"/accounts/{aid}"
            initial = (await client.get(profile)).json()
            assert initial["delete_blocker"] is None
            original = (await client.get(accounts)).json()["items"]
            revision = {row["id"]: row["revision"] for row in original}
            headers = {"If-Match": f'"creator-revision-{initial["revision"]}"'}
            binding = {"If-Match": f'"account-revision-{revision[str(aid)]}"'}

            async def blocked(reason: str) -> None:
                message = (await client.get(profile)).json()["delete_blocker"]
                assert reason in message
                rows = (await client.get(accounts)).json()["items"]
                causes = {row["id"]: row["delete_blocker"] for row in rows}
                assert causes[str(aid)] == message
                assert causes[str(other)] is None
                for path, match in [(profile, headers), (account, binding)]:
                    result = await client.delete(path, headers=match)
                    assert result.status_code == 409
                    assert result.json()["detail"] == message

            now = datetime.now(UTC)
            async with database.session() as db, db.begin():
                db.add(
                    RecordingRun(
                        id=sid, session_id=sid, run_no=1, fence=1, state="RECORDING", started_at=now
                    )
                )
            await blocked("停止录制")
            async with database.session() as db, db.begin():
                run = await db.get(RecordingRun, sid)
                assert run
                assert run.state == "RECORDING"
                assert not run.process_info.get("manual_stop")
                run.state = "STOPPING"
            await blocked("正在封存")
            async with database.session() as db, db.begin():
                run = await db.get(RecordingRun, sid)
                assert run
                run.state = "STOPPED"
                run.ended_at = now
                db.add(
                    RecordingLease(
                        id=sid,
                        creator_id=creator,
                        account_id=aid,
                        session_id=sid,
                        owner_id="fixture",
                        fence=1,
                        heartbeat_at=now,
                        expires_at=now + timedelta(minutes=5),
                    )
                )
            await blocked("租约")
            async with database.session() as db, db.begin():
                lease = await db.get(RecordingLease, sid)
                assert lease
                lease.expires_at = now
                db.add(
                    Task(
                        id=sid,
                        content_id=content,
                        kind="runtime.fake",
                        state="SUCCESS",
                        idempotency_key=str(sid),
                    )
                )
                db.add(
                    Task(
                        id=child,
                        kind="runtime.fake",
                        state="RETRY_WAITING",
                        idempotency_key=str(child),
                    )
                )
                await db.flush()
                db.add(TaskDependency(task_id=child, depends_on_id=sid))
            await blocked("重试")
            async with database.session() as db, db.begin():
                task = await db.get(Task, child)
                assert task
                task.state = "FAILED"
                task.result_manifest = {"failure": {"side_effect_state": "unknown"}}
            await blocked("对账")
            # 待处理作品只限制其发布账号。完成处理后可独立解绑。
            video = uuid4()
            async with database.session() as db, db.begin():
                db.add(
                    Content(
                        id=video, creator_id=creator, kind="video", title="模拟作品", state="active"
                    )
                )
                await db.flush()
                db.add(
                    Publication(
                        creator_id=creator,
                        content_id=video,
                        account_id=other,
                        platform="douyin",
                        external_id=str(video),
                        canonical_url="https://example.invalid/video",
                    )
                )
                db.add(
                    Task(
                        id=video,
                        content_id=video,
                        kind="runtime.fake",
                        state="WAITING_BUDGET",
                        idempotency_key=str(video),
                    )
                )
            other_match = {"If-Match": f'"account-revision-{revision[str(other)]}"'}
            rows = (await client.get(accounts)).json()["items"]
            by_account = {row["id"]: row["delete_blocker"] for row in rows}
            assert "对账" in by_account[str(aid)]
            assert "尚未结束" in by_account[str(other)]
            assert (
                await client.delete(f"/accounts/{other}", headers=other_match)
            ).status_code == 409
            async with database.session() as db, db.begin():
                work = await db.get(Task, video)
                assert work
                work.state = "SUCCESS"
            assert (
                await client.delete(f"/accounts/{other}", headers=other_match)
            ).status_code == 204
            assert (await client.delete(profile, headers=headers)).status_code == 412
            async with database.session() as db, db.begin():
                task = await db.get(Task, child)
                assert task
                task.result_manifest = {}
                live = await db.get(LiveSession, sid)
                assert live
                assert live.state == "ACTIVE"
            assert (await client.delete(account, headers=binding)).status_code == 204
            latest = (await client.get(profile)).json()
            assert latest["delete_blocker"] is None
            headers["If-Match"] = f'"creator-revision-{latest["revision"]}"'
            assert (await client.delete(profile, headers=headers)).status_code == 204
            async with database.session() as db:
                assert await db.get(LiveSession, sid)
                assert await db.get(Task, child)
    finally:
        await database.dispose()
