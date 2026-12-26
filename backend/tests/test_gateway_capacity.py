"""只使用合成请求和内存信号，验证公共出口的排队、超时和回收。"""

import asyncio
from collections.abc import Callable, Coroutine
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.auth import gateway
from finintel.auth.gateway import Request, _GatewayCapacity, _priority_read
from finintel.auth.live_endpoints import (
    BILI_IDENTITY_ENDPOINT,
    REFERER,
    ROOM_ENDPOINT,
    STATUS_ENDPOINT,
)

ASSET = Request(platform="bilibili", resource="asset", url="https://cdn.example/app.js")
PROFILE = Request(platform="bilibili", url="https://space.bilibili.com/42")
IDENTITY = Request(platform="bilibili", url=BILI_IDENTITY_ENDPOINT)
ROOM = Request(platform="bilibili", url=ROOM_ENDPOINT + "?room_id=42")
QR = Request(
    platform="bilibili", url="https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
)
DIRECT = Request(
    platform="douyin",
    direct=True,
    url=STATUS_ENDPOINT
    + "?user_ids=42&aid=1&distribution_scenes=1&channel=web&a_bogus="
    + "a" * 64,
    headers={"referer": REFERER, "user-agent": "fixture"},
)


@pytest.mark.parametrize(
    "req",
    [
        ASSET,
        PROFILE,
        IDENTITY.model_copy(update={"resource": "asset"}),
        ROOM.model_copy(update={"resource": "avatar"}),
        Request(platform="bilibili", url="https://api.bilibili.com/x/space/wbi/acc/info"),
        Request(platform="douyin", url="https://www.douyin.com/aweme/v1/web/user/profile/other/"),
        Request(platform="bilibili", url="https://b23.tv/abc", resource="share"),
        Request(platform="douyin", url=BILI_IDENTITY_ENDPOINT),
        Request(platform="bilibili", url=ROOM_ENDPOINT + "/other", headers={"priority": "1"}),
        DIRECT.model_copy(update={"url": STATUS_ENDPOINT + "?user_ids=42"}),
        DIRECT.model_copy(update={"platform": "bilibili"}),
        ASSET.model_copy(update={"direct": True}),
    ],
)
def test_assets_profiles_and_untrusted_markers_cannot_claim_reserved_capacity(req: Request) -> None:
    assert not _priority_read(req)


@pytest.mark.parametrize(
    "req",
    [
        Request(platform="douyin", url="https://www.douyin.com/aweme/v1/web/user/profile/self/"),
        Request(platform="douyin", url="https://www.douyin.com/passport/web/get_qrcode/"),
        Request(platform="douyin", scope="a" * 32, url="https://verify.snssdk.com/captcha/get"),
        Request(platform="douyin", scope="a" * 32, url="https://img.byteimg.com/verify.jpg"),
        Request(
            platform="douyin",
            scope="a" * 32,
            url="https://verify.snssdk.com/captcha/verify",
            submission="e30=",
        ),
    ],
)
def test_authorization_and_verification_keep_access_to_reserved_capacity(req: Request) -> None:
    assert _priority_read(req)


async def _pass(capacity: _GatewayCapacity, req: Request) -> None:
    async with capacity.slot(req):
        pass


def test_profile_burst_leaves_four_slots_for_auth_and_live_but_never_exceeds_twelve() -> None:
    async def exercise() -> None:
        capacity = _GatewayCapacity()
        async with asyncio.timeout(2), AsyncExitStack() as low:
            for req in (PROFILE, ASSET) * 4:
                await low.enter_async_context(capacity.slot(req))
            pending = asyncio.create_task(_pass(capacity, ASSET))
            await asyncio.sleep(0)
            assert not pending.done()
            async with AsyncExitStack() as high:
                for req in (IDENTITY, ROOM, DIRECT, QR):
                    await high.enter_async_context(capacity.slot(req))
                extra = asyncio.create_task(_pass(capacity, ROOM))
                await asyncio.sleep(0)
                assert not extra.done()
            await extra
            assert not pending.done()
        await pending

    asyncio.run(exercise())


def test_cancelling_waiters_releases_each_acquired_slot() -> None:
    async def exercise() -> None:
        capacity = _GatewayCapacity()
        async with asyncio.timeout(2), AsyncExitStack() as full:
            for _ in range(12):
                await full.enter_async_context(capacity.slot(IDENTITY))
            # 前八个已拿到后台名额但仍等待总名额，第九个在后台队列里。
            pending = [asyncio.create_task(_pass(capacity, PROFILE)) for _ in range(9)]
            await asyncio.sleep(0)
            for task in pending:
                assert not task.done()
                task.cancel()
            for task in pending:
                with pytest.raises(asyncio.CancelledError):
                    await task
        async with asyncio.timeout(2), AsyncExitStack() as occupied:
            for _ in range(8):
                await occupied.enter_async_context(capacity.slot(ASSET))
            for _ in range(4):
                await occupied.enter_async_context(capacity.slot(DIRECT))

    asyncio.run(exercise())


def test_serve_shares_capacity_and_cancellation_unblocks_the_next_asset() -> None:
    async def exercise() -> None:
        # 直接调用注册给私有套接字的处理函数，无文件写入、监听端口或外部连接。
        server = Mock(spec=asyncio.Server)
        with (
            patch.object(asyncio, "start_unix_server", return_value=server) as start,
            patch.object(Path, "chmod"),
        ):
            await gateway.serve()
            assert start.await_args is not None
            handle: Callable[
                [asyncio.StreamReader, asyncio.StreamWriter], Coroutine[object, object, None]
            ] = start.await_args.args[0]

        writers: list[Mock] = []

        def request(req: Request) -> asyncio.Task[None]:
            reader = asyncio.StreamReader()
            reader.feed_data(req.model_dump_json().encode() + b"\n")
            writer = Mock(spec=asyncio.StreamWriter)
            writers.append(writer)
            return asyncio.create_task(handle(reader, writer))

        started: asyncio.Queue[Request] = asyncio.Queue()

        async def fetch(req: Request, *_: object) -> tuple[dict[str, str], bytes]:
            started.put_nowait(req)
            if req == ASSET:
                await asyncio.Event().wait()
            return {}, b"ok"

        async with asyncio.timeout(2):
            with patch.object(gateway, "fetch", AsyncMock(side_effect=fetch)) as mocked:
                active = [request(ASSET) for _ in range(8)]
                for _ in active:
                    assert await started.get() == ASSET
                queued = request(ASSET)
                await request(IDENTITY)
                assert await started.get() == IDENTITY
                assert started.empty()
                active[0].cancel()
                with pytest.raises(asyncio.CancelledError):
                    await active[0]
                assert await started.get() == ASSET
                for task in [*active[1:], queued]:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                assert mocked.await_count == 10
                for writer in writers:
                    writer.close.assert_called_once_with()

    asyncio.run(exercise())


def test_queue_and_transfer_share_one_deadline_and_failures_return_capacity() -> None:
    async def exercise() -> None:
        capacity = _GatewayCapacity()
        async with asyncio.timeout(2), AsyncExitStack() as held:
            for _ in range(7):
                await held.enter_async_context(capacity.slot(ASSET))
            for _ in range(4):
                await held.enter_async_context(capacity.slot(ROOM))
            with pytest.raises(OSError, match="模拟读取失败"):
                async with capacity.slot(PROFILE):
                    raise OSError("模拟读取失败")
            with patch.object(gateway, "GATEWAY_TIMEOUT", 0), pytest.raises(TimeoutError):
                async with capacity.slot(ASSET):
                    await asyncio.sleep(0)
            await held.enter_async_context(capacity.slot(ASSET))
            for req, budget in ((PROFILE, "GATEWAY_TIMEOUT"), (DIRECT, "DIRECT_GATEWAY_TIMEOUT")):
                with patch.object(gateway, budget, 0), pytest.raises(TimeoutError):
                    await _pass(capacity, req)
        await _pass(capacity, ASSET)

    asyncio.run(exercise())
