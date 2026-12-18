"""博主配置版本与更新通知。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import ResourceRevision
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic


async def notify_creator(db: AsyncSession, creator_id: UUID) -> None:
    await DomainEventWriter().append(
        db,
        topic=EventTopic.CREATOR_UPDATED,
        object_id=creator_id,
        payload={"resource_id": creator_id},
    )


async def bump_creator(db: AsyncSession, creator_id: UUID) -> None:
    # 调用者已经持有博主行锁，旧档案没有版本行时视为版本 0。
    version = await db.get(ResourceRevision, ("creator", str(creator_id)))
    if version is None:
        db.add(ResourceRevision(resource_type="creator", resource_key=str(creator_id), revision=1))
    else:
        version.revision += 1
        version.updated_at = datetime.now(UTC)
    await db.flush()
    await notify_creator(db, creator_id)
