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
    manual_room_id: str | None = Field(None, pattern=r"^[1-9][0-9]{0,31}$", strict=True)

    @model_validator(mode="after")
    def separate_room(self) -> Self:
        if self.manual_room_id is not None and len(self.model_fields_set) != 1:
            raise ValueError("请单独保存手填直播间")
        return self

    publication_enabled: bool | None = Field(None, strict=True)
    live_enabled: bool | None = Field(None, strict=True)


class LivePlatformWrite(Input):
    account_id: UUID | None


class AfterLive(Input):
    session_id: UUID
    action: Literal["disable", "deactivate", "switch", "cancel"]
    target_id: UUID | None = None

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if (self.action == "switch") != (self.target_id is not None):
            raise ValueError("只有切换平台时必须指定目标账号")
        return self


class AfterLiveEvent(BaseModel):
    id: UUID
    at: datetime
    session_id: UUID
    action: Literal["disable", "deactivate", "switch"]
    status: Literal["scheduled", "applied", "cancelled", "expired"]
    target_id: UUID | None
    platform: Platform | None
    reason: Literal["target_unavailable", "state_changed"] | None


class CreatorView(BaseModel):
    after_live_history: list[AfterLiveEvent] = Field(default_factory=list)
    active_session_id: UUID | None = None
    closing_session_id: UUID | None = None
    after_live: AfterLive | None = None
    id: UUID
    name: str
    active: bool
    live_platform: Platform | None
    created_at: datetime
    revision: int


class RecordingStop(BaseModel):
    state: Literal["STOPPING", "STOPPED", "FAILED"]


class AccountView(BaseModel):
    active_session_id: UUID | None = None
    closing_session_id: UUID | None = None
    recording_session_id: UUID | None = None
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
    platform_nickname: str | None = Field(default=None, max_length=120)
    douyin_handle: str | None = None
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


class CreatorDetail(CreatorView):
    delete_blocker: str | None


class AccountDetail(AccountView):
    delete_blocker: str | None


class CreatorPage(Page[CreatorView]):
    total_count: int = Field(ge=0)
    accounts: list[AccountView]


class AccountProfile(Input):
    platform: Platform
    profile_url: str = Field(max_length=512)


class ReplacementCheck(AccountProfile):
    session_id: UUID


class ReplacementPreview(Input):
    session_id: UUID
    run_id: UUID
    external_id: str = Field(max_length=512)
    uid: str = Field(pattern=r"^[0-9]+$")
    nickname: str | None = Field(max_length=120)


class AccountReplacement(AccountProfile):
    confirm_stop: ReplacementPreview | None = Field(default=None, exclude_if=lambda v: v is None)


class AccountWrite(AccountProfile):
    live_enabled: bool = Field(strict=True)
    publication_enabled: bool = Field(strict=True)


class CreatorProfilePreview(Input):
    external_id: str = Field(max_length=512)
    uid: str = Field(pattern=r"^[0-9]+$")
    nickname: str | None = Field(max_length=120)
    owner_id: UUID | None
    owner_name: str | None = Field(max_length=120)


class CreatorProfileAdd(AccountWrite):
    name: Name
    external_id: str = Field(max_length=512)
    uid: str = Field(pattern=r"^[0-9]+$")
