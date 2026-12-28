"""账号命令及与业务写入原子提交的脱敏回执。"""

import re
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.creator_models import (
    AccountProfile,
    AccountView,
    AccountWrite,
    CreatorProfileAdd,
    ReplacementCheck,
    ReplacementPreview,
)
from finintel.collection.rooms import Live
from finintel.db.models import ApiIdempotency, PlatformAccount
from finintel.db.session import Database


class BindingCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str = Field(pattern="^[0-9a-f]{64}$")
    checksum: str = Field(pattern="^[0-9a-f]{64}$")

    @property
    def identity(self) -> tuple[str, str, str]:
        if isinstance(self, AddProfile):
            return ("local", "addCreatorFromProfile", self.key)
        if isinstance(self, Bind) and self.replacement:
            return ("local", "replaceAccount", self.key)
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


class LookupProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    action: Literal["lookup_profile"] = "lookup_profile"
    body: AccountProfile


class AddProfile(BindingCommand):
    action: Literal["add_profile"] = "add_profile"
    creator_id: UUID
    body: CreatorProfileAdd


class PreviewBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    action: Literal["preview_binding"] = "preview_binding"
    creator_id: UUID
    account_id: UUID
    revision: int
    body: ReplacementCheck


class Replacement(BaseModel):
    confirmation: ReplacementPreview | None = Field(default=None, exclude_if=lambda v: v is None)
    model_config = ConfigDict(extra="forbid", frozen=True)
    account_id: UUID
    revision: int = Field(ge=0, le=2**63 - 1)


class Bind(BindingCommand):
    action: Literal["bind"] = "bind"
    creator_id: UUID
    body: AccountWrite
    replacement: Replacement | None = None


class Refresh(BindingCommand):
    action: Literal["refresh"] = "refresh"
    account_id: UUID
    revision: int = Field(ge=0, le=2**63 - 1)


class StaleBinding(ValueError):
    pass


def douyin_handle(value: object) -> str | None:
    if isinstance(value, str) and value != "0" and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
        return value
    return None


def public_nickname(value: object) -> str | None:
    if isinstance(value, str):
        name = value.strip()
        if 0 < len(name) <= 120 and name.isprintable():
            return name
    return None


def public_profile(name: object, unique_id: object = None) -> dict[str, str]:
    fields = {}
    if nickname := public_nickname(name):
        fields["nickname"] = nickname
    if handle := douyin_handle(unique_id):
        fields["unique_id"] = handle
    return fields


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
                if field
                not in {
                    "platform_nickname",
                    "recording_session_id",
                    "active_session_id",
                    "closing_session_id",
                    "douyin_handle",
                    "profile_url",
                    "external_id",
                    "revision",
                    "live_status",
                }
            },
            "platform_nickname": public_nickname((row.profile or {}).get("nickname")),
            "douyin_handle": douyin_handle((row.profile or {}).get("unique_id"))
            if row.platform == "douyin"
            else None,
            "profile_url": prefix + row.external_uid,
            "external_id": row.external_uid,
            "revision": row.room_binding_revision,
            "live_status": status,
        }
    )
