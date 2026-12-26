"""在独立临时库先核验空表，接着验证同一事务内的新场次及下播保护。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
from live_fixture import create_live

from finintel.db.models import LiveSession
from finintel.db.session import Database, DatabaseSettings
from finintel.live_maintenance import _RECENT_WORK
from finintel.live_policy import eligible_page, enable_standard_processing


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
def test_new_live_and_recent_closure_keep_fast_checks() -> None:
    async def run() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            async with database.session() as db:
                prior = await db.scalar(_RECENT_WORK)
            _, _, sid = await create_live(database)
            async with database.session() as db:
                await enable_standard_processing(db)
                assert await db.scalar(_RECENT_WORK) is True
                live = await db.get(LiveSession, sid)
                assert live is not None
                for stage in ("asr", "correction"):
                    assert sid in (await eligible_page(db, stage, None))[0]
                live.state = "CLOSED"
                live.ended_at = datetime.now(UTC)
                await db.flush()
                assert await db.scalar(_RECENT_WORK) is True
                live.ended_at -= timedelta(hours=1)
                await db.flush()
                assert await db.scalar(_RECENT_WORK) is prior
                live.state = "FINALIZING"
                await db.flush()
                assert await db.scalar(_RECENT_WORK) is True
        finally:
            await database.dispose()

    asyncio.run(run())
