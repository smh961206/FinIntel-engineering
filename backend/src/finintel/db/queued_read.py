"""单用户、无参数、逐请求鉴权后的只读快照。"""

import asyncio
from collections.abc import Awaitable, Callable

from pydantic import BaseModel

from finintel.heartbeat import count_activity, measure_activity


def queued_read[T: BaseModel](
    name: str, read: Callable[[], Awaitable[T]]
) -> Callable[[], Awaitable[T]]:
    """只合并还未开始的下一轮，保证新请求不会读到请求前的快照。"""
    slot = asyncio.Lock()
    pending: asyncio.Task[T] | None = None

    async def run() -> T:
        nonlocal pending
        with measure_activity(f"{name}.queue"):
            await slot.acquire()
        pending = None
        try:
            return await read()
        finally:
            slot.release()

    async def load() -> T:
        nonlocal pending
        if pending is None:
            pending = asyncio.create_task(run())
            # 所有等待者断开时也要收取异常，避免记录未处理的数据库错误。
            pending.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        else:
            count_activity(f"{name}.join")
        return (await asyncio.shield(pending)).model_copy(deep=True)

    return load
