"""临时 PG17：总结任务终态通知在事务提交后送达专用监听连接。"""

import asyncio
import os
from contextlib import suppress
from uuid import uuid4

import pytest

from finintel.db.notifications import notify_summary_transition
from finintel.db.session import Database, DatabaseSettings
from finintel.live_maintenance import SummaryWake, listen_summary_transitions


@pytest.mark.integration
@pytest.mark.skipif(
    not (os.getenv("M004_APP_ASYNC_DSN") and os.getenv("M004_APP_SYNC_DSN")),
    reason="需要临时 PG17",
)
def test_summary_transition_wakes_listener_after_commit() -> None:
    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        wake = SummaryWake()
        content = uuid4()
        listener = asyncio.create_task(
            listen_summary_transitions(os.environ["M004_APP_SYNC_DSN"], wake)
        )
        try:
            for _ in range(20):
                await asyncio.sleep(0.05)
                async with database.session_factory.begin() as session:
                    await notify_summary_transition(session, content)
                try:
                    await asyncio.wait_for(wake.wait(), timeout=0.2)
                    break
                except TimeoutError:
                    continue
            assert wake.is_set()
            assert list(wake.pending) == [content]
        finally:
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener
            await database.dispose()

    asyncio.run(scenario())
