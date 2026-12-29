"""共享页面的只读快照按轮合并，计时不包含业务参数。"""

import asyncio
from collections import Counter
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from finintel.db.queued_read import queued_read
from finintel.heartbeat import measure_activity, record_duration


class Sample(BaseModel):
    revision: int


def test_only_waiting_reads_join_and_cancel_does_not_drop_other_waiters() -> None:
    async def check() -> None:
        entered = asyncio.Event()
        finish = asyncio.Event()
        calls = 0

        async def read() -> Sample:
            nonlocal calls
            calls += 1
            entered.set()
            await finish.wait()
            return Sample(revision=calls)

        load = queued_read("services", read)
        first = asyncio.ensure_future(load())
        await entered.wait()
        following = [asyncio.ensure_future(load()) for _ in range(5)]
        await asyncio.sleep(0)
        following[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await following[0]
        assert calls == 1
        finish.set()
        assert (await first).revision == 1
        results = await asyncio.gather(*following[1:])
        assert calls == 2
        assert all(r.revision == 2 for r in results)
        results[0].revision = 9
        assert results[1].revision == 2
        assert (await load()).revision == 3

    asyncio.run(check())


def test_failed_snapshot_releases_slot_and_counts_slow_errors() -> None:
    async def check() -> None:
        calls = 0

        async def read() -> Sample:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("private")
            return Sample(revision=calls)

        load = queued_read("snapshot", read)
        with pytest.raises(TimeoutError):
            await load()
        assert (await load()).revision == 2

    counts: Counter[str] = Counter()
    with patch("finintel.heartbeat._counts", counts):
        asyncio.run(check())
        assert counts["snapshot.queue.calls"] == 2
        with (
            patch("finintel.heartbeat.time.monotonic_ns", side_effect=[0, 5_000_000_000]),
            pytest.raises(TimeoutError),
            measure_activity("auth.connection"),
        ):
            raise TimeoutError("private")
        record_duration("auth.connection", 300_000)
        assert counts["auth.connection.errors"] == 1
        assert counts["auth.connection.us"] == 5_300_000
        assert counts["auth.connection.ge_300ms"] == 2
        assert counts["auth.connection.ge_1000ms"] == counts["auth.connection.ge_5000ms"] == 1
        assert "private" not in str(counts)
