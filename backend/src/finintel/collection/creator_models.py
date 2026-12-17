"""M1-01 本地博主档案和平台账号的接口契约。"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finintel.auth.platform_credentials import Platform
from finintel.collection.rooms import Live

Name = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreatorWrite(Input):
    name: Name
    active: bool = Field(True, strict=True)


class Patch(Input):
    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.model_fields_set or None in self.model_dump(exclude_unset=True).values():
            raise ValueError("请指定至少一个非空字段")
        return self


class CreatorPatch(Patch):
    name: Name | None = None
    active: bool | None = Field(None, strict=True)


class AccountPatch(Patch):
    publication_enabled: bool | None = Field(None, strict=True)
    live_enabled: bool | None = Field(None, strict=True)


class LivePlatformWrite(Input):
    account_id: UUID | None


class CreatorView(BaseModel):
    id: UUID
    name: str
    active: bool
    live_platform: Platform | None
    created_at: datetime
    revision: int


class AccountView(BaseModel):
    id: UUID
    creator_id: UUID
    platform: Platform
    external_id: str
    profile_url: str
    live_enabled: bool
    publication_enabled: bool
    revision: int
    room_id: str | None
    platform_user_id: str | None
    web_rid: str | None
    room_binding_state: Literal[
        "UNRESOLVED", "RESOLVING", "VERIFIED", "UNKNOWN", "INVALID", "CONFLICT"
    ]
    room_id_source: str | None
    live_status: Live = "UNKNOWN"  # 历史幂等回执没有检查结果
    room_checked_at: datetime | None
    room_error_code: str | None
    room_binding_revision: int


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None


class CreatorPage(Page[CreatorView]):
    accounts: list[AccountView]


class AccountWrite(Input):
    platform: Platform
    profile_url: str = Field(max_length=512)
    live_enabled: bool = Field(strict=True)
    publication_enabled: bool = Field(strict=True)
