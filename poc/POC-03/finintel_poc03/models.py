from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Platform(StrEnum):
    BILIBILI = "bilibili"
    DOUYIN = "douyin"


class AuthState(StrEnum):
    UNCONFIGURED = "UNCONFIGURED"
    AUTHORIZING = "AUTHORIZING"
    VALID = "VALID"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    ERROR = "ERROR"


class QrState(StrEnum):
    WAITING = "WAITING"
    SCANNED = "SCANNED"
    CONFIRMED = "CONFIRMED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class LiveState(StrEnum):
    LIVE = "LIVE"
    OFFLINE = "OFFLINE"
    UNKNOWN = "UNKNOWN"


class PublicationKind(StrEnum):
    VIDEO = "VIDEO"
    IMAGE_TEXT = "IMAGE_TEXT"
    # Retained for platforms such as Douyin; all Bilibili Opus values normalize to IMAGE_TEXT.
    ARTICLE = "ARTICLE"
    TEXT_POST = "TEXT_POST"
    REPOST = "REPOST"


class ErrorCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    NO_ROOM = "NO_ROOM"
    ROOM_NOT_FOUND = "ROOM_NOT_FOUND"
    TARGET_MISMATCH = "TARGET_MISMATCH"
    NOT_LIVE = "NOT_LIVE"
    AUTH_EXPIRED = "AUTH_EXPIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    RATE_LIMITED = "RATE_LIMITED"
    NETWORK_ERROR = "NETWORK_ERROR"
    PLATFORM_UNAVAILABLE = "PLATFORM_UNAVAILABLE"
    TARGET_ABSENT = "TARGET_ABSENT"
    CONTENT_DELETED = "CONTENT_DELETED"
    MEDIA_EXPIRED = "MEDIA_EXPIRED"
    UNSUPPORTED_FEATURE = "UNSUPPORTED_FEATURE"
    UNSUPPORTED_LIVE_FORMAT = "UNSUPPORTED_LIVE_FORMAT"
    SCHEMA_CHANGED = "SCHEMA_CHANGED"


class CapabilityState(StrEnum):
    SUPPORTED = "SUPPORTED"
    NEEDS_AUTH = "NEEDS_AUTH"
    NEEDS_PERMISSION = "NEEDS_PERMISSION"
    UNSUPPORTED = "UNSUPPORTED"
    UNVERIFIED = "UNVERIFIED"


class MatrixStatus(StrEnum):
    PASS = "PASS"
    PARTIAL_PASS = "PARTIAL_PASS"
    BLOCKED = "BLOCKED"
    FAIL = "FAIL"
    NOT_TESTED = "NOT_TESTED"


class EvidenceScope(StrEnum):
    OFFLINE_FAKE = "OFFLINE_FAKE"
    REAL_AUTH_REQUIRED = "REAL_AUTH_REQUIRED"


class AuthStatus(StrictModel):
    platform: Platform
    state: AuthState
    checked_at: datetime
    identity_label: str | None = None
    credential_version: int | None = Field(default=None, ge=1)
    requires_rescan: bool = False

    @field_validator("checked_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("checked_at must be timezone-aware")
        return value.astimezone(UTC)


class CreatorProfile(StrictModel):
    platform: Platform
    platform_creator_id: str
    display_name: str
    canonical_url: str
    observed_at: datetime
    room_id: str | None = None
    web_rid: str | None = None

    @field_validator("observed_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def enforce_platform_room_identity(self) -> CreatorProfile:
        if self.platform == Platform.BILIBILI and self.web_rid is not None:
            raise ValueError("Bilibili profiles use room_id, not web_rid")
        if self.platform == Platform.DOUYIN and self.room_id is not None:
            raise ValueError("Douyin profiles use web_rid, not room_id")
        return self


class LiveSnapshot(StrictModel):
    platform: Platform
    account_id: str
    room_id: str | None = None
    web_rid: str | None = None
    state: LiveState
    observed_at: datetime
    started_at: datetime | None = None
    provider_session_id: str | None = None
    title: str | None = None
    evidence_kind: str

    @field_validator("observed_at", "started_at")
    @classmethod
    def require_aware_time(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def unknown_must_not_claim_live_times(self) -> LiveSnapshot:
        if self.platform == Platform.BILIBILI:
            if not self.room_id or self.web_rid is not None:
                raise ValueError("Bilibili live snapshots require room_id only")
        elif self.platform == Platform.DOUYIN:
            if self.room_id is not None:
                raise ValueError("Douyin live snapshots use web_rid, not room_id")
            if (
                self.state == LiveState.LIVE
                and self.web_rid is None
                and self.provider_session_id is None
            ):
                raise ValueError("Douyin LIVE snapshots require web_rid or provider_session_id")
        if self.state in {LiveState.OFFLINE, LiveState.UNKNOWN} and self.started_at is not None:
            raise ValueError("non-LIVE snapshots must not assert started_at")
        return self


class MediaDescriptor(StrictModel):
    platform: Platform
    media_id: str
    kind: str
    protocol_hint: str | None = None
    codec_hint: str | None = None
    expires_at: datetime | None = None
    access_reference: SecretStr
    authorized_scope: str

    @model_validator(mode="after")
    def reject_non_https_media_reference(self) -> MediaDescriptor:
        value = self.access_reference.get_secret_value()
        if not value.startswith("https://") and not value.startswith("secret-ref://"):
            raise ValueError("media access reference must remain an internal secret reference")
        return self


class VideoPart(StrictModel):
    part_id: str
    page_no: int = Field(ge=1)
    title: str
    duration_ms: int = Field(ge=0)


class PublicationSummary(StrictModel):
    platform: Platform
    publication_id: str
    kind: PublicationKind
    title: str
    published_at: datetime | None
    canonical_url: str
    pinned: bool = False
    is_new_after_baseline: bool = False

    @field_validator("published_at")
    @classmethod
    def require_aware_time(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("published_at must be timezone-aware")
        return value.astimezone(UTC)


class PublicationPage(StrictModel):
    platform: Platform
    items: tuple[PublicationSummary, ...]
    next_cursor: str | None = None
    has_more: bool = False
    observed_at: datetime
    schema_version: str

    @field_validator("observed_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value.astimezone(UTC)


class PublicationDetail(StrictModel):
    summary: PublicationSummary
    body_text: str | None = None
    image_ids: tuple[str, ...] = ()
    video_parts: tuple[VideoPart, ...] = ()
    repost_of: str | None = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    observed_at: datetime

    @field_validator("observed_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value.astimezone(UTC)


class CapabilityEvidence(StrictModel):
    capability: str
    platform: Platform
    status: MatrixStatus
    scope: EvidenceScope
    evidence: tuple[str, ...]
    limitations: tuple[str, ...]
    observed_latency_ms: float | None = Field(default=None, ge=0)
    platform_version: str
    authorization_reference: str


class CapabilityMatrix(StrictModel):
    platform: Platform
    generated_at: datetime
    environment: str
    rows: tuple[CapabilityEvidence, ...]

    @field_validator("generated_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("generated_at must be timezone-aware")
        return value.astimezone(UTC)


class PlatformRequest(StrictModel):
    platform: Platform
    operation: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class PlatformError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool,
        retry_after_s: float | None = None,
        trace_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after_s = retry_after_s
        self.trace_id = trace_id
        self.details = details

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "retryable": self.retryable,
            "retry_after_s": self.retry_after_s,
            "trace_id": self.trace_id,
            "message": self.message,
            "details": self.details,
        }
