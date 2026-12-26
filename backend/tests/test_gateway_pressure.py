"""用真实临时 Unix 套接字验证私有出口。上游全部合成，不解析域名。"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import pytest

from finintel.auth import gateway
from finintel.auth.gateway import Request, exchange
from finintel.auth.live_endpoints import BILI_IDENTITY_ENDPOINT, ROOM_ENDPOINT, STATUS_ENDPOINT

BACKGROUND = (
    Request(platform="bilibili", url="https://space.bilibili.com/42"),
    Request(platform="douyin", url="https://www.douyin.com/aweme/v1/web/user/profile/other/"),
    Request(platform="bilibili", resource="avatar", url="https://img.example/a"),
    Request(platform="douyin", resource="avatar", url="https://img.example/b"),
)
FOREGROUND = (
    Request(platform="bilibili", url=BILI_IDENTITY_ENDPOINT),
    Request(platform="douyin", url="https://www.douyin.com/aweme/v1/web/user/profile/self/"),
    Request(platform="bilibili", url=ROOM_ENDPOINT + "?room_id=42"),
    Request(
        platform="douyin",
        direct=True,
        url=STATUS_ENDPOINT
        + "?user_ids=42&aid=1&distribution_scenes=1&channel=web&a_bogus="
        + "a" * 64,
    ),
)
type Result = tuple[dict[str, str], bytes]


@asynccontextmanager
async def local_gateway(fetch: Callable[..., Awaitable[Result]]) -> AsyncIterator[Path]:
    # macOS 的 Unix 套接字路径上限较短。隔离目录只归本次测试使用。
    with TemporaryDirectory(dir="/tmp") as folder, patch.object(gateway, "fetch", fetch):
        path = Path(folder) / "egress.sock"
        async with await gateway.serve(path):
            yield path


def test_mixed_gateway_latency() -> None:
    """只测本地通道。分位数用于复查，不能当作平台延迟或固定的通过阈值。"""

    async def fetch(req: Request, *_: object) -> Result:
        await asyncio.sleep(0.002)
        return {}, req.url.encode()

    async def exercise() -> None:
        batch = BACKGROUND * 12 + FOREGROUND * 4
        timings: dict[str, list[float]] = {"资料和头像": [], "身份和监控": []}

        async def run(req: Request, path: Path) -> float:
            start = perf_counter()
            _, data = await exchange(req, path)
            assert data == req.url.encode()
            return (perf_counter() - start) * 1000

        async with local_gateway(fetch) as path:
            for index in range(32):
                samples = await asyncio.gather(*(run(req, path) for req in batch))
                if index >= 2:
                    for req, elapsed in zip(batch, samples, strict=True):
                        timings["资料和头像" if req in BACKGROUND else "身份和监控"].append(elapsed)
        for group, values in timings.items():
            values.sort()
            quantiles = [round(values[ceil(len(values) * p / 100) - 1], 2) for p in (50, 95, 99)]
            print(group, len(values), "次，P50/P95/P99 毫秒", quantiles)
        assert [len(values) for values in timings.values()] == [1440, 480]

    asyncio.run(exercise())


def test_mixed_bursts_keep_four_slots_and_recover_after_disconnect() -> None:
    async def exercise() -> None:
        active: Counter[str] = Counter()
        peak: Counter[str] = Counter()
        entered: asyncio.Queue[Request] = asyncio.Queue()
        release = asyncio.Event()
        idle = asyncio.Event()

        async def fetch(req: Request, *_: object) -> Result:
            group = "background" if req in BACKGROUND else "foreground"
            active[group] += 1
            peak[group] = max(peak[group], active[group])
            peak["total"] = max(peak["total"], active.total())
            entered.put_nowait(req)
            idle.clear()
            try:
                await release.wait()
                return {}, req.platform.encode()
            finally:
                active[group] -= 1
                if not active.total():
                    idle.set()

        async with local_gateway(fetch) as path:
            for _ in range(3):
                release.clear()
                low = [asyncio.create_task(exchange(req, path)) for req in BACKGROUND * 12]
                for _ in range(8):
                    assert await entered.get() in BACKGROUND
                high = [asyncio.create_task(exchange(req, path)) for req in FOREGROUND]
                selected = [await entered.get() for _ in FOREGROUND]
                assert sorted(req.url for req in selected) == sorted(req.url for req in FOREGROUND)
                assert active == {"foreground": 4, "background": 8}
                # 客户端取消，不持有服务端任务的引用。排队请求也不能晚到后继续发出。
                for task in low + high:
                    task.cancel()
                results = await asyncio.gather(*low, *high, return_exceptions=True)
                assert all(isinstance(result, asyncio.CancelledError) for result in results)
                await asyncio.wait_for(idle.wait(), 2)
                release.set()
                fresh = await asyncio.gather(*(exchange(req, path) for req in FOREGROUND))
                assert fresh == [({}, req.platform.encode()) for req in FOREGROUND]
                assert all(req in FOREGROUND for req in [await entered.get() for _ in FOREGROUND])
                assert entered.empty()
            assert peak == {"foreground": 4, "background": 8, "total": 12}

    asyncio.run(asyncio.wait_for(exercise(), 8))


@pytest.mark.parametrize(
    "frame", [b"", b"[{},4]\nxy", b"[{},4", b"null\n", b'[{"retry-after":1},0]\n']
)
def test_incomplete_reply_is_a_transport_failure(frame: bytes) -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readline()
            writer.write(frame)
            await writer.drain()
        finally:
            writer.close()

    async def exercise() -> None:
        with TemporaryDirectory(dir="/tmp") as folder:
            path = Path(folder) / "egress.sock"
            async with await asyncio.start_unix_server(handle, path):
                for req in FOREGROUND:
                    with pytest.raises(OSError, match="出口响应"):
                        await exchange(req, path)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "req",
    [
        Request(
            platform="bilibili",
            url="https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
        ),
        Request(platform="douyin", url="https://www.douyin.com/passport/web/get_qrcode/"),
        Request(platform="douyin", scope="a" * 32, url="https://verify.snssdk.com/captcha/get"),
        Request(
            platform="douyin",
            scope="a" * 32,
            url="https://verify.snssdk.com/captcha/verify",
            submission="e30=",
        ),
    ],
)
def test_disconnect_does_not_cancel_or_repeat_interactive_operation(req: Request) -> None:
    async def exercise() -> None:
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = 0

        async def fetch(current: Request, *_: object) -> Result:
            nonlocal calls
            assert current == req
            calls += 1
            started.set()
            await release.wait()
            finished.set()
            return {}, b"ok"

        async with asyncio.timeout(3), local_gateway(fetch) as path:
            task = asyncio.create_task(exchange(req, path))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # 同一套接字的就绪检查完成后，原客户端断连已可见。
            reader, writer = await asyncio.open_unix_connection(path)
            try:
                writer.write(b"ready\n")
                assert await reader.readline() == b"ready\n"
            finally:
                writer.close()
            release.set()
            await finished.wait()
            assert calls == 1

    asyncio.run(exercise())
