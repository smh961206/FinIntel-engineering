"""仅重试已经完整回滚、没有外部 I/O 的本地数据库事务。"""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any

from sqlalchemy.exc import DBAPIError


class TextInFlight(ValueError):
    """输入暂时有正在提交的文字修订。下一事务重新读取并核验。"""


def local_transaction[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Coroutine[Any, Any, R]]:
    @wraps(fn)
    async def run(*args: P.args, **kwargs: P.kwargs) -> R:
        for delay in (0.12, 0.38, 1.0, 0.0):
            try:
                return await fn(*args, **kwargs)
            except (DBAPIError, TextInFlight) as exc:
                if not delay:
                    raise
                if isinstance(exc, DBAPIError) and (
                    exc.connection_invalidated
                    or getattr(exc.orig, "sqlstate", None) not in {"40P01", "40001", "55P03"}
                ):
                    raise
            # 调用方的 UnitOfWork 在异常退出时已回滚并归还连接。
            await asyncio.sleep(delay)
        raise AssertionError("本地重试次数无效")

    return run
