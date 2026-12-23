from uuid import UUID

import pytest

from finintel.timeline.analysis import AnalysisHandler


class _Runtime:
    def __init__(self) -> None:
        self.released = 0

    async def release_waiting_tasks(self) -> int:
        self.released += 1
        return 0


class _NoPlan(AnalysisHandler):
    def __init__(self) -> None:
        pass

    async def plan(self, *, live: bool, selected: UUID | None = None):
        return None


@pytest.mark.anyio
async def test_summary_scan_can_skip_scheduler_owned_waiting_release() -> None:
    handler = _NoPlan()
    runtime = _Runtime()

    assert await handler.scan(runtime, live=False, release_waiting=False) is None
    assert runtime.released == 0

    assert await handler.scan(runtime, live=False) is None
    assert runtime.released == 1
