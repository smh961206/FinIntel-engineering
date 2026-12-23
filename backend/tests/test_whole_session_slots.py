import asyncio

from finintel.timeline.whole_session import _Slots


def test_timeline_reserves_one_slot_and_summary_can_expand_after_it_finishes() -> None:
    async def run() -> None:
        slots = _Slots()
        await slots.acquire("timeline")
        await slots.acquire("summary")
        blocked = asyncio.create_task(slots.acquire("summary"))
        await asyncio.sleep(0)
        assert not blocked.done()

        await slots.release("timeline")
        await slots.timeline_finished()
        await asyncio.wait_for(blocked, timeout=1)
        await slots.release("summary")
        await slots.release("summary")

    asyncio.run(run())
