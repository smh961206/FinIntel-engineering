"""M1-14 FLOW-15。只由 --worker-window 在独立 PG17 上运行十分钟，不计入短回归。"""

import asyncio

import pytest
import test_worker_backlog_pg as backlog
from test_worker_stream_pg import _check_target, _waves

batch = backlog.batch


@pytest.mark.integration
def test_sustained_overload_then_catch_up(batch: backlog.Batch) -> None:
    _check_target()
    asyncio.run(_waves(batch, arrivals=6, long_window=True))
