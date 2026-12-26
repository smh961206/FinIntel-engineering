"""只读浏览器资源的关闭任务由适配器持有，收尾不占用已完成响应的时限。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from playwright.async_api import Error


class ReadCleanup:
    def __init__(self) -> None:
        self._closing: dict[object, asyncio.Task[None]] = {}

    def pending(self, resource: object) -> bool:
        return resource in self._closing

    async def close(self, resource: object, action: Callable[[], Awaitable[None]]) -> None:
        async def finish() -> None:
            try:
                await action()
            except (Error, OSError):
                logging.getLogger(__name__).warning("browser_read stage=close outcome=failed")

        task = asyncio.create_task(finish())
        self._closing[resource] = task

        def settled(done: asyncio.Task[None]) -> None:
            self._closing.pop(resource, None)
            if not done.cancelled() and done.exception() is not None:
                logging.getLogger(__name__).error("browser_read stage=close outcome=unexpected")

        task.add_done_callback(settled)
        # 先发出关闭指令，调用方自身的取消仍向外传播。
        await asyncio.sleep(0)

    async def drain(self) -> None:
        """等待者被取消时保留清理任务，后续进入同一上下文时仍要等待。"""
        if self._closing:
            await asyncio.wait(self._closing.values())
