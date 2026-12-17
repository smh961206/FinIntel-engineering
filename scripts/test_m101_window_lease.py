"""只使用临时控制端和合成帧。"""

import asyncio

import pytest
from m101_window_lease import Lease, controller


def test_replay_and_restart() -> None:
    old = Lease(30)
    frame = old.challenge()
    assert old.accept(frame)
    assert old.active()
    old.challenge()
    assert not old.accept(frame)
    assert not old.active()
    fresh = Lease(30)
    fresh.challenge()
    assert not fresh.accept(frame)
    with pytest.raises(RuntimeError):
        fresh.challenge()


def test_late_result_and_cancellation() -> None:
    for mode in ("cancel", "deadline", "heartbeat"):
        lease = Lease(30)
        frame = lease.challenge()
        if mode == "cancel":
            lease.revoke()
        elif mode == "deadline":
            lease.deadline = 0
        else:
            lease.reply_by = 0
        assert not lease.accept(frame)
        assert not lease.active()


def test_no_completion_message() -> None:
    lease = Lease(30)
    lease.challenge()
    assert not lease.accept(b"completed")
    assert not lease.active()


def test_competing_controllers() -> None:
    asyncio.run(compete())


async def compete() -> None:
    lease = Lease(30)
    async with controller(lease) as child:
        with pytest.raises(RuntimeError):
            async with controller(lease):
                pytest.fail("重复接管")
        assert await lease.check(child)
        assert child.stdin is not None
        child.stdin.close()
        assert await asyncio.wait_for(child.wait(), 3) == 0
        assert not await lease.check(child)
    with pytest.raises(RuntimeError):
        async with controller(lease):
            pytest.fail("复用已撤销的代次")
    async with controller(Lease(30)) as fresh:
        assert fresh.returncode is None


def test_wrong_platform_and_duplicate_request() -> None:
    wrong = Lease(30)
    assert not wrong.accept(wrong.challenge().replace(b"douyin", b"others", 1))
    lease = Lease(30)
    frame = lease.challenge()
    with pytest.raises(RuntimeError):
        lease.challenge()
    assert not lease.accept(frame)


def test_actual_expiration() -> None:
    asyncio.run(expire())


async def expire() -> None:
    lease = Lease(0.5)
    async with controller(lease) as child:
        assert lease.active()
        await asyncio.sleep(0.55)
        assert not lease.active()
        assert not await lease.check(child)
        assert lease.revoked
