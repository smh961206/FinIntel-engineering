"""账号命令及与业务写入原子提交的脱敏回执。"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.creator_models import AccountView, AccountWrite
from finintel.collection.rooms import Live
from finintel.db.models import ApiIdempotency, PlatformAccount
from finintel.db.session import Database


class BindingCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str = Field(pattern="^[0-9a-f]{64}$")
    checksum: str = Field(pattern="^[0-9a-f]{64}$")

    @property
    def identity(self) -> tuple[str, str, str]:
        return (
            "local",
            "bindAccount" if isinstance(self, Bind) else "refreshRoomBinding",
            self.key,
        )

    async def replay(self, db: Database) -> AccountView | None:
        async with db.session() as session:
            row = await session.get(ApiIdempotency, self.identity)
            if not row:
                return None
            if row.request_digest != self.checksum or row.response_status != 200:
                raise ValueError("幂等键冲突")
            return AccountView.model_validate(row.response_body)

    def record(
        self, session: AsyncSession, account: PlatformAccount, *, status: Live = "UNKNOWN"
    ) -> None:
        actor, operation, key = self.identity
        session.add(
            ApiIdempotency(
                actor_scope=actor,
                operation_id=operation,
                idempotency_key=key,
                request_digest=self.checksum,
                response_status=200,
                response_body=account_view(account, status).model_dump(mode="json"),
                expires_at=datetime.now(UTC) + timedelta(days=7),
            )
        )


class Bind(BindingCommand):
    action: Literal["bind"] = "bind"
    creator_id: UUID
    body: AccountWrite


class Refresh(BindingCommand):
    action: Literal["refresh"] = "refresh"
    account_id: UUID
    revision: int = Field(ge=0, le=2**63 - 1)


class StaleBinding(ValueError):
    pass


def account_view(row: PlatformAccount, status: Live = "UNKNOWN") -> AccountView:
    prefix = (
        "https://space.bilibili.com/"
        if row.platform == "bilibili"
        else "https://www.douyin.com/user/"
    )
    return AccountView.model_validate(
        {
            **{
                field: getattr(row, field)
                for field in AccountView.model_fields
                if field not in {"profile_url", "external_id", "revision", "live_status"}
            },
            "profile_url": prefix + row.external_uid,
            "external_id": row.external_uid,
            "revision": row.room_binding_revision,
            "live_status": status,
        }
    )
