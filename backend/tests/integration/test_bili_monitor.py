"""临时 PG17 中使用真实租约逻辑与合成响应模拟轮询期间的绑定变更。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select, update

from finintel.auth.platform_credentials import ActiveCredential, PlatformCredentialStore
from finintel.auth.platform_sessions import IdentityAdapter, PlatformSessions, Verdict
from finintel.db.models import Creator, PlatformAccount
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.monitor import observe_bili_account
from finintel.recording.session import Session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_monitor_rechecks_binding() -> None:
    asyncio.run(_verify())


async def _verify() -> None:
    database = Database(
        DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"], pool_size=1, max_overflow=0)
    )
    try:
        creator, _, session = await create_live(database)
        async with database.session() as db:
            account = (
                await db.scalars(
                    select(PlatformAccount).where(PlatformAccount.creator_id == creator)
                )
            ).one()
        store = Mock(spec=PlatformCredentialStore)
        store.active = AsyncMock(
            return_value=ActiveCredential("bilibili", uuid4(), "fixture", b"fixture", "VALID", None)
        )
        store.decrypt.return_value = b"synthetic"
        store.record_check = AsyncMock(return_value=True)
        identity = Mock(spec=IdentityAdapter)
        identity.verify = AsyncMock(return_value=Verdict.VALID)
        sessions = PlatformSessions(store, identity)

        now = datetime.now(UTC)
        codec = {
            "codec_name": "avc",
            "drm": False,
            "current_qn": 10000,
            "base_url": "/stream.flv",
            "url_info": [
                {
                    "host": "https://cdn.example",
                    "extra": f"?expires={int(now.timestamp()) + 3600}&fixture=private",
                }
            ],
        }
        stream = {
            "protocol_name": "http_stream",
            "format": [{"format_name": "flv", "codec": [codec]}],
        }

        class Adapter:
            calls = 0

            async def get_room_play_info(self, room_id: str, state: bytes) -> dict[str, object]:
                assert state == b"synthetic"
                self.calls += 1
                # 单连接池保证请求期间原查询已释放连接。
                async with database.session_factory.begin() as db:
                    if self.calls == 2:
                        await db.execute(
                            update(PlatformAccount)
                            .where(PlatformAccount.id == account.id)
                            .values(room_binding_revision=PlatformAccount.room_binding_revision + 1)
                        )
                    if self.calls == 3:
                        await db.execute(
                            update(Creator).where(Creator.id == creator).values(active=False)
                        )
                return {
                    "code": 0,
                    "data": {
                        "uid": account.external_uid,
                        "room_id": room_id,
                        "live_status": 1,
                        "is_hidden": False,
                        "is_locked": False,
                        "encrypted": False,
                        "playurl_info": {"playurl": {"stream": [stream]}},
                    },
                }

        adapter = Adapter()
        previous = Session(session, now - timedelta(seconds=1), status="UNKNOWN")
        for n, error in enumerate([None, "BINDING_STALE", "BINDING_STALE", "BINDING_UNAVAILABLE"]):
            at = now + timedelta(seconds=n)
            poll = await observe_bili_account(database, sessions, adapter, account.id, at)
            assert poll.observation.error == error
            assert "private" not in repr(poll)
            assert poll.candidates.status == ("UNAVAILABLE" if error else "READY")
            if error:
                assert not poll.candidates.items
            else:
                assert poll.candidates.items[0].protocol == "FLV"
            current = poll.apply(previous, matched_session=session)
            assert current.status == ("UNKNOWN" if error else "LIVE")
            if error:
                with pytest.raises(ValueError, match="不允许开录"):
                    current.begin_run()
            previous = current
        assert adapter.calls == 3
        identity.verify.assert_awaited_once()
    finally:
        await database.dispose()


@pytest.mark.parametrize("case", ["normal", "changed", "missed"])
def test_next_bili_is_single_use(case: str) -> None:
    asyncio.run(_next_bili(case))


async def _next_bili(case: str) -> None:
    from finintel.collection.bili_next import NextBili
    from finintel.collection.live_sessions import observe_session
    from finintel.collection.rooms import Observation
    from finintel.db.models import LiveSession, MonitorCursor
    from finintel.recording.bili_watch import state

    db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"], pool_size=1, max_overflow=0))
    try:
        creator, _, anchor = await create_live(db)
        other, _, _ = await create_live(db)
        async with db.session_factory.begin() as tx:
            prior = await tx.get(LiveSession, anchor)
            assert prior
            account = await tx.get(PlatformAccount, prior.account_id)
            assert account
            plan = NextBili(anchor, uuid4(), account.room_binding_revision)
            assert not await plan.eligible(tx, account)
            prior.state, prior.platform_state, prior.ended_at = (
                "CLOSED",
                "OFFLINE",
                datetime.now(UTC),
            )
            await tx.flush()
            another = await tx.scalar(
                select(PlatformAccount).where(PlatformAccount.creator_id == other)
            )
            assert another
            assert not await plan.eligible(tx, another)
        assert await state(db, plan) == "WAITING"
        for i in range(2):
            async with db.session_factory.begin() as tx:
                owner = await tx.get(Creator, creator, with_for_update=True)
                current = await tx.get(PlatformAccount, account.id, with_for_update=True)
                assert owner
                assert current
                if case == "changed":
                    current.room_binding_revision += 1
                cursor = MonitorCursor(
                    account_id=current.id, kind="live", state="OFFLINE", cursor_data={}
                )
                obs = Observation("LIVE", binding=current.room_id)
                result = await observe_session(
                    tx,
                    owner,
                    current,
                    cursor,
                    obs,
                    datetime.now(UTC),
                    reservation=None if i == 0 and case == "missed" else plan,
                )
                assert (result["session_id"] == str(plan.scope)) == (i == 0 and case == "normal")
                assert not await plan.eligible(tx, current)
            if case == "normal" and i == 0:
                assert await state(db, plan) == "ACTIVE/PENDING"
            async with db.session_factory.begin() as tx:
                await tx.execute(
                    update(LiveSession)
                    .where(LiveSession.account_id == account.id, LiveSession.state == "ACTIVE")
                    .values(state="CLOSED", platform_state="OFFLINE", ended_at=datetime.now(UTC))
                )
        if case == "normal":
            assert await state(db, plan) == "CLOSED"
        else:
            with pytest.raises(ValueError, match="预留失效"):
                await state(db, plan)
    finally:
        await db.dispose()


def test_next_bili_timing_read_only() -> None:
    asyncio.run(_measure_window())


async def _measure_window() -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from finintel.collection.bili_next import NextBili
    from finintel.db.models import Content, LiveSession, MonitorCursor
    from finintel.recording import bili_timing

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, sid = await create_live(database)
        start = datetime.now(UTC)
        async with database.session_factory.begin() as tx:
            live = await tx.get(LiveSession, sid)
            assert live
            account = await tx.get(PlatformAccount, live.account_id)
            assert account
            plan = NextBili(uuid4(), sid, account.room_binding_revision)
            content = uuid4()
            tx.add(
                Content(
                    id=content,
                    creator_id=live.creator_id,
                    kind="live",
                    title="上场",
                    state="active",
                )
            )
            await tx.flush()
            prior = LiveSession(
                id=plan.after,
                content_id=content,
                clock_origin_at=live.detected_at - timedelta(hours=1),
                creator_id=live.creator_id,
                account_id=live.account_id,
                room_id=live.room_id,
                detected_at=live.detected_at - timedelta(hours=1),
                ended_at=live.detected_at - timedelta(minutes=1),
                state="CLOSED",
                platform_state="OFFLINE",
            )
            tx.add(prior)
            live.state, live.platform_state = "SUSPECT_END", "OFFLINE"
            tx.add(
                MonitorCursor(
                    account_id=live.account_id,
                    kind="live",
                    state="OFFLINE",
                    cursor_data={
                        "session_id": str(sid),
                        "revision": plan.revision,
                        "offline_since": start.isoformat(),
                    },
                    last_success_at=start,
                )
            )

        times = iter((60, 120))

        async def advance(_: int) -> None:
            elapsed = next(times)
            async with database.session_factory.begin() as tx:
                current = await tx.get(LiveSession, sid)
                assert current
                cursor = (
                    await tx.scalars(
                        select(MonitorCursor).where(MonitorCursor.account_id == current.account_id)
                    )
                ).one()
                cursor.last_success_at = start + timedelta(seconds=elapsed)
                if elapsed == 120:
                    current.state = "CLOSED"
                    current.ended_at = cursor.last_success_at

        context = SimpleNamespace(database=database, close=AsyncMock())
        with (
            patch(
                "finintel.recording.bili_timing.RuntimeContext.build",
                AsyncMock(return_value=context),
            ),
            patch.object(bili_timing, "asyncio", SimpleNamespace(sleep=advance)),
        ):
            assert await bili_timing.measure(plan) == 0
        context.close.assert_awaited_once()
    finally:
        await database.dispose()
