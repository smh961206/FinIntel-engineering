"""合成直播样本，无平台凭证或网络访问。"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from finintel.db.models import Content, Creator, LiveSession, PlatformAccount
from finintel.db.session import Database


async def create_live(database: Database) -> tuple[UUID, UUID, UUID]:
    creator, content, account, session = (uuid4() for _ in range(4))
    now = datetime.now(UTC)
    async with database.session() as db, db.begin():
        db.add(Creator(id=creator, name="离线测试"))
        await db.flush()
        db.add(
            PlatformAccount(
                id=account,
                creator_id=creator,
                platform="bilibili",
                external_uid=str(creator.int),
                live_enabled=True,
                room_id="123",
                room_binding_state="VERIFIED",
            )
        )
        db.add(Content(id=content, creator_id=creator, kind="live", title="合成流", state="active"))
        await db.flush()
        db.add(
            LiveSession(
                id=session,
                content_id=content,
                creator_id=creator,
                account_id=account,
                room_id="123",
                platform_state="LIVE",
                state="ACTIVE",
                detected_at=now,
                clock_origin_at=now,
            )
        )
    return creator, content, session
