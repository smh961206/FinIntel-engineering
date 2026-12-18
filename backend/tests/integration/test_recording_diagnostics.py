"""临时 PG17，持有有效租约时不访问媒体卷。"""

import asyncio
import os
from pathlib import Path

import pytest
from live_fixture import create_live

from finintel.db.session import Database, DatabaseSettings
from finintel.recording.diagnostics import diagnose_tail
from finintel.recording.lease import PgLeaseStore

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_diagnostic_lease(tmp_path: Path) -> None:
    asyncio.run(_verify(tmp_path))
    assert not list(tmp_path.iterdir())


async def _verify(root: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        store = PgLeaseStore(database)
        ticket = await store.acquire(creator, session, {"synthetic": True, "start_ms": 0})
        active = await diagnose_tail(database, root, ticket.run_id)
        assert active.needs_review
        assert active.findings[0].status == "PENDING"
        await store.update(ticket, {}, terminal="FAILED")
        ended = await diagnose_tail(database, root, ticket.run_id)
        assert ended.findings[0].status == "MISSING"
        with pytest.raises(ValueError, match="合成录制"):
            await diagnose_tail(database, root, creator)
    finally:
        await database.dispose()
