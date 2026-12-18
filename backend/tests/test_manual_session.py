import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from finintel.auth.handoff import Binding, BusinessVerification, ManualSession, Pointer, Rejected

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x01\x40\x00\x00\x00\x60"
OWNER = Binding(owner=uuid4(), proof="1" * 64)


def session() -> ManualSession:
    return ManualSession(OWNER, uuid4(), datetime.now(UTC) + timedelta(seconds=10), lambda: None)


def test_identity_and_replay() -> None:
    async def exercise() -> None:
        manual = session()
        for other in (
            None,
            Binding(owner=uuid4(), proof=OWNER.proof),
            Binding(owner=OWNER.owner, proof="2" * 64),
        ):
            with pytest.raises(Rejected) as denied:
                manual.authorize(other)
            assert denied.value.status == 403
        manual.authorize(OWNER)
        receiver = AsyncMock()
        task = asyncio.create_task(manual.interact(PNG, receiver))
        await asyncio.sleep(0)
        frame = manual.frame()
        assert frame
        event = Pointer(generation=frame.generation, sequence=1, x=1, y=2, phase="down")
        await manual.send("key", event)
        with pytest.raises(Rejected):
            await manual.send("key", event)
        with pytest.raises(Rejected):
            await task
        receiver.assert_awaited_once_with(event)
        assert manual.frame() is None

    asyncio.run(exercise())


def test_inflight_cancel() -> None:
    async def exercise() -> None:
        manual = session()
        started, release = asyncio.Event(), asyncio.Event()

        async def held(_: Pointer) -> None:
            started.set()
            await release.wait()

        view = asyncio.create_task(manual.interact(PNG, held))
        await asyncio.sleep(0)
        frame = manual.frame()
        assert frame
        event = Pointer(generation=frame.generation, sequence=1, x=1, y=2, phase="down")
        sending = asyncio.create_task(manual.send("key", event))
        await asyncio.wait_for(started.wait(), 1)
        manual.close()
        release.set()
        for task in (view, sending):
            with pytest.raises(Rejected):
                await task
        assert manual.frame() is None

    asyncio.run(exercise())


def test_stale_generation() -> None:
    async def exercise() -> None:
        manual = session()
        receiver = AsyncMock()
        first = asyncio.create_task(manual.interact(PNG, receiver))
        await asyncio.sleep(0)
        frame = manual.frame()
        assert frame
        event = Pointer(generation=frame.generation, sequence=1, x=1, y=2, phase="down")
        await manual.send("down", event)
        await manual.send("up", event.model_copy(update={"sequence": 2, "phase": "up"}))
        await first
        assert not manual.active
        second = asyncio.create_task(manual.interact(PNG, receiver))
        await asyncio.sleep(0)
        with pytest.raises(Rejected):
            await manual.send("stale", event)
        with pytest.raises(Rejected):
            await second
        assert receiver.await_count == 2

    asyncio.run(exercise())


def test_expired_and_silent() -> None:
    async def exercise() -> None:
        receiver = AsyncMock()
        expired = ManualSession(
            OWNER, uuid4(), datetime.now(UTC) - timedelta(seconds=1), lambda: None
        )
        with pytest.raises(Rejected):
            await expired.interact(PNG, receiver)
        manual = session()
        with pytest.raises(Rejected) as lost:
            await asyncio.wait_for(manual.interact(PNG, receiver), 3)
        assert lost.value.status == 410
        assert not manual.active
        receiver.assert_not_awaited()

    asyncio.run(exercise())


def test_concurrent_input_revokes_and_withdraws() -> None:
    async def exercise() -> None:
        withdrawn = []
        manual = ManualSession(
            OWNER,
            uuid4(),
            datetime.now(UTC) + timedelta(seconds=20),
            lambda: withdrawn.append(True),
        )
        received = asyncio.Event()
        release = asyncio.Event()

        async def held(_: Pointer) -> None:
            received.set()
            await release.wait()

        view = asyncio.create_task(manual.interact(PNG, held))
        await asyncio.sleep(0)
        assert withdrawn == [True]
        frame = manual.frame()
        assert frame
        event = Pointer(generation=frame.generation, sequence=1, x=5, y=10, phase="down")
        first = asyncio.create_task(manual.send("first", event))
        await asyncio.wait_for(received.wait(), 1)
        with pytest.raises(Rejected) as conflict:
            await manual.send("second", event)
        assert conflict.value.status == 409
        release.set()
        for task in (first, view):
            with pytest.raises(Rejected):
                await task
        assert not manual.active

    asyncio.run(exercise())


def test_business_verification_has_one_owner_and_no_replay() -> None:
    async def exercise() -> None:
        channel = BusinessVerification()
        waiting = asyncio.create_task(channel.offer())
        await asyncio.wait_for(channel.available.wait(), 1)
        identifier = channel.id
        assert identifier
        with pytest.raises(Rejected):
            channel.access(identifier, OWNER)
        manual = channel.access(identifier, OWNER, claim=True)
        assert await waiting is manual
        assert not channel.available.is_set()
        with pytest.raises(Rejected):
            channel.access(identifier, Binding(owner=OWNER.owner, proof="2" * 64), claim=True)
        channel.close()
        with pytest.raises(Rejected):
            manual.authorize(OWNER)
        with pytest.raises(Rejected):
            channel.access(identifier, OWNER, claim=True)

    asyncio.run(exercise())
