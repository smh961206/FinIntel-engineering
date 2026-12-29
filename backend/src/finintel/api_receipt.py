"""在同一事务中保留成功写入的回执，相同键和不同请求冲突。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Header, HTTPException
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import ApiIdempotency

WriteKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


async def write_receipt(
    db: AsyncSession, identity: tuple[str, str, str], request_digest: str
) -> ApiIdempotency:
    await db.execute(
        insert(ApiIdempotency)
        .values(
            actor_scope=identity[0],
            operation_id=identity[1],
            idempotency_key=identity[2],
            request_digest=request_digest,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        .on_conflict_do_nothing()
    )
    receipt = await db.get(ApiIdempotency, identity, with_for_update=True)
    if receipt is None or receipt.request_digest != request_digest:
        raise HTTPException(409, "幂等键已用于其他请求")
    return receipt
