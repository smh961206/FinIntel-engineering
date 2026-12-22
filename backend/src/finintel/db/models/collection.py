"""Identity, publication, recording and media ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finintel.db.base import (
    Base,
    JsonObject,
    UTCDateTime,
    UUIDType,
    created_at_column,
    empty_json_object,
    optional_datetime,
    required_datetime,
    uuid_primary_key,
)


class Creator(Base):
    __tablename__ = "creators"

    id: Mapped[uuid.UUID] = uuid_primary_key()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    config: Mapped[JsonObject] = empty_json_object()
    archived_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class PlatformCredential(Base):
    __tablename__ = "platform_credentials"
    __table_args__ = (
        CheckConstraint("platform IN ('bilibili','douyin')", name="ck_platform"),
        Index(
            "uq_active_credential",
            "platform",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_id: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    checked_at: Mapped[datetime | None] = optional_datetime()
    revoked_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class PlatformAccount(Base):
    __tablename__ = "platform_accounts"
    __table_args__ = (
        CheckConstraint(
            """
                (room_id IS NULL OR (platform='bilibili' AND room_id ~ '^[1-9][0-9]*$'))
                AND (platform_user_id IS NULL OR (platform='douyin'
                    AND platform_user_id ~ '^[1-9][0-9]*$'))
                AND (web_rid IS NULL OR (platform='douyin' AND web_rid ~ '^[0-9]+$'))
        """,
            name="ck_room_platform",
        ),
        CheckConstraint(
            """
                room_binding_revision >= 0 AND room_binding_state IN
                    ('UNRESOLVED','RESOLVING','VERIFIED','UNKNOWN','INVALID','CONFLICT')
                AND (room_binding_state <> 'VERIFIED' OR room_id IS NOT NULL
                    OR (web_rid IS NOT NULL AND platform_user_id IS NOT NULL))
        """,
            name="ck_room_state",
        ),
        CheckConstraint(
            "archived_at IS NULL OR (NOT live_enabled AND NOT publication_enabled)",
            name="ck_archived_account_disabled",
        ),
        Index(
            "uq_current_platform_identity",
            "platform",
            "external_uid",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
        Index(
            "uq_current_creator_platform",
            "creator_id",
            "platform",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
        UniqueConstraint("id", "creator_id"),
        UniqueConstraint("id", "platform"),
        CheckConstraint("platform IN ('bilibili','douyin')", name="ck_platform"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.creators.id"), nullable=False
    )
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    archived_at: Mapped[datetime | None] = optional_datetime()
    external_uid: Mapped[str] = mapped_column(Text, nullable=False)
    room_id: Mapped[str | None] = mapped_column(Text)
    platform_user_id: Mapped[str | None] = mapped_column(Text)
    web_rid: Mapped[str | None] = mapped_column(Text)
    room_binding_state: Mapped[str] = mapped_column(Text, server_default=text("'UNRESOLVED'"))
    room_id_source: Mapped[str | None] = mapped_column(Text)
    room_checked_at: Mapped[datetime | None] = optional_datetime()
    room_error_code: Mapped[str | None] = mapped_column(Text)
    room_binding_revision: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    live_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    publication_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    profile: Mapped[JsonObject] = empty_json_object()
    created_at: Mapped[datetime] = created_at_column()


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index(
            "uq_auth_active_platform",
            "platform",
            unique=True,
            postgresql_where=text("state IN ('pending','scanned')"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = required_datetime()
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.platform_credentials.id")
    )
    error_code: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class MonitorCursor(Base):
    __tablename__ = "monitor_cursors"
    __table_args__ = (
        UniqueConstraint("account_id", "kind"),
        CheckConstraint("kind IN ('live','publication')", name="ck_monitor_kind"),
        Index("ix_cursor_poll", "next_poll_at"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.platform_accounts.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    cursor_data: Mapped[JsonObject] = empty_json_object()
    last_success_at: Mapped[datetime | None] = optional_datetime()
    next_poll_at: Mapped[datetime | None] = optional_datetime()
    state: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class Content(Base):
    __tablename__ = "contents"
    __table_args__ = (
        UniqueConstraint("id", "creator_id"),
        ForeignKeyConstraint(
            ("merged_into_id", "creator_id"),
            ("finintel.contents.id", "finintel.contents.creator_id"),
        ),
        CheckConstraint(
            "merged_into_id IS NULL OR merged_into_id <> id",
            name="ck_content_not_self_merged",
        ),
        CheckConstraint(
            "kind IN ('live','video','image_text','article','text','repost')",
            name="ck_content_kind",
        ),
        Index(
            "ix_contents_feed",
            text("first_published_at DESC"),
            text("id"),
            postgresql_where=text("merged_into_id IS NULL AND archived_at IS NULL"),
        ),
        Index(
            "ix_contents_creator",
            "creator_id",
            text("first_published_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.creators.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    first_published_at: Mapped[datetime | None] = optional_datetime()
    origin_at: Mapped[datetime | None] = optional_datetime()
    capture_completed_at: Mapped[datetime | None] = optional_datetime()
    state: Mapped[str] = mapped_column(Text, nullable=False)
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    archived_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class Publication(Base):
    __tablename__ = "publications"
    __table_args__ = (
        UniqueConstraint("platform", "external_id"),
        ForeignKeyConstraint(
            ("account_id", "creator_id"),
            ("finintel.platform_accounts.id", "finintel.platform_accounts.creator_id"),
            name="publications_account_id_creator_id_fkey",
        ),
        ForeignKeyConstraint(
            ("account_id", "platform"),
            ("finintel.platform_accounts.id", "finintel.platform_accounts.platform"),
            name="publications_account_id_platform_fkey",
        ),
        ForeignKeyConstraint(
            ("content_id", "creator_id"),
            ("finintel.contents.id", "finintel.contents.creator_id"),
            name="publications_content_id_creator_id_fkey",
        ),
        Index(
            "ix_publications_content",
            "content_id",
            text("published_at DESC"),
        ),
        Index(
            "ix_publications_account",
            "account_id",
            text("published_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    creator_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    content_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime | None] = optional_datetime()
    first_seen_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )
    availability: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'available'")
    )
    created_at: Mapped[datetime] = created_at_column()


class PublicationVersion(Base):
    __tablename__ = "publication_versions"
    __table_args__ = (
        UniqueConstraint("publication_id", "revision"),
        UniqueConstraint("id", "publication_id"),
        CheckConstraint("revision > 0", name="ck_publication_revision_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    publication_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.publications.id"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body_text: Mapped[str | None] = mapped_column(Text)
    source_hash: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[JsonObject] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    observed_at: Mapped[datetime] = required_datetime()
    created_at: Mapped[datetime] = created_at_column()


class ContentRelation(Base):
    __tablename__ = "content_relations"
    __table_args__ = (
        CheckConstraint("source_id <> target_id", name="ck_relation_not_self"),
        UniqueConstraint("source_id", "target_id", "relation_type"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    target_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    relation_type: Mapped[str] = mapped_column(Text, nullable=False)
    mapping: Mapped[JsonObject] = empty_json_object()
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at_column()


class DedupReview(Base):
    __tablename__ = "dedup_reviews"
    __table_args__ = (
        CheckConstraint("left_id < right_id", name="ck_dedup_order"),
        UniqueConstraint("left_id", "right_id", "algorithm_version"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    left_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    right_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    algorithm_version: Mapped[str] = mapped_column(Text, nullable=False)
    signals: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class MergeOperation(Base):
    __tablename__ = "merge_operations"
    __table_args__ = (
        CheckConstraint("source_id <> target_id", name="ck_merge_not_self"),
        CheckConstraint("operation IN ('merge','split')", name="ck_merge_operation"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    review_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.dedup_reviews.id")
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    target_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    reverse_of: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.merge_operations.id")
    )
    before_after: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class LiveSession(Base):
    __tablename__ = "live_sessions"
    __table_args__ = (
        UniqueConstraint("content_id"),
        UniqueConstraint("id", "creator_id"),
        UniqueConstraint("id", "account_id"),
        ForeignKeyConstraint(
            ("content_id", "creator_id"),
            ("finintel.contents.id", "finintel.contents.creator_id"),
        ),
        ForeignKeyConstraint(
            ("account_id", "creator_id"),
            ("finintel.platform_accounts.id", "finintel.platform_accounts.creator_id"),
        ),
        CheckConstraint(
            "state IN ('ACTIVE','SUSPECT_END','FINALIZING','CLOSED','INTERRUPTED')",
            name="ck_live_session_state",
        ),
        Index(
            "uq_open_live_session",
            "account_id",
            unique=True,
            postgresql_where=text("state IN ('ACTIVE','SUSPECT_END','FINALIZING')"),
        ),
        Index(
            "uq_external_session",
            "account_id",
            "external_session_key",
            unique=True,
            postgresql_where=text("external_session_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    content_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    external_session_key: Mapped[str | None] = mapped_column(Text)
    platform_title: Mapped[str | None] = mapped_column(Text)
    room_id: Mapped[str] = mapped_column(Text, nullable=False)
    platform_state: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime | None] = optional_datetime()
    detected_at: Mapped[datetime] = required_datetime()
    ended_at: Mapped[datetime | None] = optional_datetime()
    clock_origin_at: Mapped[datetime] = required_datetime()
    created_at: Mapped[datetime] = created_at_column()


class RecordingLease(Base):
    __tablename__ = "recording_leases"
    __table_args__ = (
        UniqueConstraint("account_id"),
        ForeignKeyConstraint(
            ("session_id", "account_id"),
            ("finintel.live_sessions.id", "finintel.live_sessions.account_id"),
            name="recording_leases_session_account_fkey",
        ),
        ForeignKeyConstraint(
            ("session_id", "creator_id"),
            ("finintel.live_sessions.id", "finintel.live_sessions.creator_id"),
        ),
        CheckConstraint("fence > 0", name="ck_recording_lease_fence_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    creator_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    owner_id: Mapped[str] = mapped_column(Text, nullable=False)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at: Mapped[datetime] = required_datetime()
    heartbeat_at: Mapped[datetime] = required_datetime()
    created_at: Mapped[datetime] = created_at_column()


class RecordingRun(Base):
    __tablename__ = "recording_runs"
    __table_args__ = (
        UniqueConstraint("session_id", "run_no"),
        CheckConstraint("run_no > 0", name="ck_recording_run_no_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.live_sessions.id"), nullable=False
    )
    run_no: Mapped[int] = mapped_column(Integer, nullable=False)
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = required_datetime()
    ended_at: Mapped[datetime | None] = optional_datetime()
    process_info: Mapped[JsonObject] = empty_json_object()
    created_at: Mapped[datetime] = created_at_column()


class RecordingGap(Base):
    __tablename__ = "recording_gaps"
    __table_args__ = (
        CheckConstraint("start_ms >= 0", name="ck_recording_gap_start"),
        CheckConstraint("end_ms > start_ms", name="ck_recording_gap_end"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.live_sessions.id"), nullable=False
    )
    start_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    end_ms: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    precision: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class MediaBlob(Base):
    __tablename__ = "media_blobs"
    __table_args__ = (
        UniqueConstraint("relative_path"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_media_blob_sha256"),
        CheckConstraint("size_bytes >= 0", name="ck_media_blob_size"),
        CheckConstraint(
            "state IN ('ready','deleting','deleted','missing','quarantined')",
            name="ck_media_blob_state",
        ),
        Index(
            "uq_ready_blob_hash",
            "sha256",
            unique=True,
            postgresql_where=text("state='ready'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    sealed_at: Mapped[datetime] = required_datetime()
    deleted_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class MediaArtifact(Base):
    __tablename__ = "media_artifacts"
    __table_args__ = (
        CheckConstraint("part_no > 0", name="ck_media_artifact_part"),
        CheckConstraint("duration_ms >= 0", name="ck_media_artifact_duration"),
        CheckConstraint(
            "retention_class IN ('seven_days','permanent','temporary')",
            name="ck_media_artifact_retention",
        ),
        Index(
            "ix_media_expiry",
            "expires_at",
            postgresql_where=text("released_at IS NULL AND NOT pinned"),
        ),
        Index(
            "ix_media_blob",
            "blob_id",
            postgresql_where=text("released_at IS NULL"),
        ),
        Index("ix_media_content", "content_id"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    content_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    publication_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.publication_versions.id")
    )
    blob_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.media_blobs.id"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.media_artifacts.id")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    part_no: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    retention_class: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime | None] = optional_datetime()
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    released_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class MediaSegment(Base):
    __tablename__ = "media_segments"
    __table_args__ = (
        UniqueConstraint("artifact_id"),
        UniqueConstraint("run_id", "track", "sequence_no"),
        CheckConstraint("track IN ('video','audio')", name="ck_media_segment_track"),
        CheckConstraint("sequence_no >= 0", name="ck_media_segment_sequence"),
        CheckConstraint("start_ms >= 0", name="ck_media_segment_start"),
        CheckConstraint("end_ms > start_ms", name="ck_media_segment_end"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.recording_runs.id"), nullable=False
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.media_artifacts.id"), nullable=False
    )
    track: Mapped[str] = mapped_column(Text, nullable=False)
    sequence_no: Mapped[int] = mapped_column(BigInteger, nullable=False)
    start_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    end_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_pts: Mapped[JsonObject] = empty_json_object()
    precision: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class Fingerprint(Base):
    __tablename__ = "fingerprints"
    __table_args__ = (
        CheckConstraint(
            "artifact_id IS NOT NULL OR publication_version_id IS NOT NULL",
            name="ck_fingerprint_has_source",
        ),
        Index("ix_fingerprint_value", "algorithm", "algorithm_version", "value"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.media_artifacts.id")
    )
    publication_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.publication_versions.id")
    )
    algorithm: Mapped[str] = mapped_column(Text, nullable=False)
    algorithm_version: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[JsonObject] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = created_at_column()


class ProviderConfig(Base):
    __tablename__ = "provider_configs"
    __table_args__ = (UniqueConstraint("provider", "capability", "model_id"),)

    id: Mapped[uuid.UUID] = uuid_primary_key()
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    capability: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    secret_ref: Mapped[str | None] = mapped_column(Text)
    config: Mapped[JsonObject] = empty_json_object()
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at_column()


class PromptTemplate(Base):
    __tablename__ = "prompt_templates"

    id: Mapped[uuid.UUID] = uuid_primary_key()
    code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    layer: Mapped[str] = mapped_column(Text, nullable=False)
    creator_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.creators.id")
    )
    created_at: Mapped[datetime] = created_at_column()


class PromptVersion(Base):
    __tablename__ = "prompt_versions"
    __table_args__ = (
        UniqueConstraint("template_id", "revision"),
        CheckConstraint("revision > 0", name="ck_prompt_revision_positive"),
        CheckConstraint(
            "state IN ('draft','published','retired','discarded')",
            name="ck_prompt_version_state",
        ),
        Index(
            "uq_published_prompt",
            "template_id",
            unique=True,
            postgresql_where=text("state='published'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    template_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.prompt_templates.id"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    variables: Mapped[JsonObject] = empty_json_object()
    output_schema: Mapped[JsonObject] = empty_json_object()
    state: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class GlossaryVersion(Base):
    __tablename__ = "glossary_versions"
    __table_args__ = (
        UniqueConstraint(
            "creator_id",
            "revision",
            name="glossary_versions_creator_id_revision_key",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("revision > 0", name="ck_glossary_revision_positive"),
        CheckConstraint(
            "state IN ('draft','published','retired','discarded')", name="ck_glossary_state"
        ),
        Index(
            "uq_glossary_published_scope",
            "creator_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("state = 'published'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    creator_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.creators.id")
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    entries: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'draft'"))
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.glossary_versions.id")
    )
    published_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


__all__ = [
    "AuthSession",
    "Content",
    "ContentRelation",
    "Creator",
    "DedupReview",
    "Fingerprint",
    "GlossaryVersion",
    "LiveSession",
    "MediaArtifact",
    "MediaBlob",
    "MediaSegment",
    "MergeOperation",
    "MonitorCursor",
    "PlatformAccount",
    "PlatformCredential",
    "PromptTemplate",
    "PromptVersion",
    "ProviderConfig",
    "Publication",
    "PublicationVersion",
    "RecordingGap",
    "RecordingLease",
    "RecordingRun",
]
