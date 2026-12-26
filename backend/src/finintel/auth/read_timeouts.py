"""平台只读请求的逐层时限（秒）。出口、私有通道、浏览器和轮询共用。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

from finintel.auth.poll_errors import VerificationStopped

GATEWAY_TIMEOUT = 10
DIRECT_GATEWAY_TIMEOUT = 20
EXCHANGE_TIMEOUT = GATEWAY_TIMEOUT + 1
DIRECT_EXCHANGE_TIMEOUT = DIRECT_GATEWAY_TIMEOUT + 2
BILIBILI_READ_TIMEOUT = EXCHANGE_TIMEOUT + 1
# scan.sock 建连和 egress.sock 代读是两条路径。前者还需由浏览器完成 TLS 和读取。
SCAN_CONNECT_TIMEOUT = 10
SCAN_PROXY_TIMEOUT = SCAN_CONNECT_TIMEOUT + 2
BILIBILI_PLAY_TIMEOUT = SCAN_PROXY_TIMEOUT + 2
DIRECT_PROBE_TIMEOUT = DIRECT_EXCHANGE_TIMEOUT + 2
DOUYIN_NAVIGATION_TIMEOUT = SCAN_PROXY_TIMEOUT + 3
DOUYIN_PAGE_OBSERVE_SECONDS = 26
DOUYIN_ROOM_TIMEOUT = DOUYIN_NAVIGATION_TIMEOUT + DOUYIN_PAGE_OBSERVE_SECONDS + 2

# 只在同一次读取和它创建的子探测之间传递。平台、账号或其他并发轮次互不影响。
_interrupted: ContextVar[asyncio.Event | None] = ContextVar(
    "verification_interrupted", default=None
)


def note_verification_interrupted() -> None:
    signal = _interrupted.get()
    if signal is not None:
        signal.set()


def verification_interrupted() -> bool:
    signal = _interrupted.get()
    return signal is not None and signal.is_set()


@asynccontextmanager
async def read_timeout(seconds: float) -> AsyncIterator[None]:
    """只有本层时限到期且页面已有明确验证信号时才转换异常。外部取消照常传播。"""
    parent = _interrupted.get()
    signal = asyncio.Event()
    token = _interrupted.set(signal)
    timer = asyncio.timeout(seconds)
    try:
        async with timer:
            yield
    except TimeoutError:
        if timer.expired() and signal.is_set():
            raise VerificationStopped("本人验证未完成") from None
        raise
    except asyncio.CancelledError:
        if parent is not None and signal.is_set():
            parent.set()
        raise
    finally:
        _interrupted.reset(token)
