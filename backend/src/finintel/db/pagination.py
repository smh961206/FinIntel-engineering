"""同一请求的计数、游标和列表共用只读快照。"""

from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def page_snapshot(db: AsyncSession) -> None:
    # 必须在第一次 SQL 前调用，避免更新或删除发生在计数与读页之间。
    await db.connection(
        execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
    )


async def count_matches(db: AsyncSession, filtered: Select[*tuple[Any, ...]]) -> int:
    """只接收已筛选、尚未添加游标和 LIMIT 的查询。"""
    query = select(func.count()).select_from(filtered.order_by(None).subquery())
    return (await db.execute(query)).scalar_one()
