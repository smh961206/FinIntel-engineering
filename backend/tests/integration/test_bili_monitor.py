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
