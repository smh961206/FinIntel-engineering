"""Research, search, budget, operations and runtime-extension ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from finintel.db.base import (
    Base,
    JsonObject,
    Money24_8,
    Money24_12,
    UTCDateTime,
    UUIDType,
    VectorValue,
    created_at_column,
    empty_json_object,
    optional_datetime,
    required_datetime,
    uuid_primary_key,
)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = uuid_primary_key()
    title: Mapped[str] = mapped_column(Text, nullable=False)
    archived_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "position"),
        CheckConstraint("position >= 0", name="ck_message_position"),
        CheckConstraint(
            "role IN ('user','assistant')",
            name="ck_message_role",
        ),
        CheckConstraint(
            "mode IN ('knowledge','web','deep')",
            name="ck_message_mode",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.conversations.id"), nullable=False
    )
    position: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    answer_document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.documents.id")
    )
    scope: Mapped[JsonObject] = empty_json_object()
    created_at: Mapped[datetime] = created_at_column()


class ResearchRun(Base):
    __tablename__ = "research_runs"
    __table_args__ = (UniqueConstraint("task_id"),)

    id: Mapped[uuid.UUID] = uuid_primary_key()
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.messages.id"), nullable=False
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.tasks.id"), nullable=False
    )
    plan: Mapped[JsonObject] = empty_json_object()
    state: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint("document_id"),
        CheckConstraint(
            "period_end IS NULL OR period_start IS NULL OR period_end > period_start",
            name="ck_report_period",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.documents.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    content_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id")
    )
    period_start: Mapped[datetime | None] = optional_datetime()
    period_end: Mapped[datetime | None] = optional_datetime()
    timezone: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'Asia/Shanghai'")
    )
    report_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = created_at_column()


class SearchChunk(Base):
    __tablename__ = "search_chunks"
    __table_args__ = (
        UniqueConstraint("version_id", "index_revision", "chunk_no"),
        CheckConstraint("chunk_no >= 0", name="ck_search_chunk_no"),
        Index("ix_search_fts", "search_vector", postgresql_using="gin"),
        Index(
            "ix_search_trgm",
            "body",
            postgresql_using="gin",
            postgresql_ops={"body": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        nullable=False,
    )
    anchor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.source_anchors.id")
    )
    chunk_no: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    segmented_text: Mapped[str] = mapped_column(Text, nullable=False)
    search_vector: Mapped[object] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('simple'::regconfig, segmented_text)", persisted=True),
    )
    index_revision: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class EmbeddingModel(Base):
    __tablename__ = "embedding_models"
    __table_args__ = (
        UniqueConstraint("id", "dimensions"),
        CheckConstraint("dimensions > 0", name="ck_embedding_dimensions"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    model_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    config: Mapped[JsonObject] = empty_json_object()
    created_at: Mapped[datetime] = created_at_column()


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        ForeignKeyConstraint(
            ("model_id", "dimensions"),
            (
                "finintel.embedding_models.id",
                "finintel.embedding_models.dimensions",
            ),
        ),
        CheckConstraint(
            "vector_dims(embedding) = dimensions",
            name="ck_embedding_matches_dimensions",
        ),
        Index("ix_embedding_model", "model_id"),
    )

    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.search_chunks.id"),
        primary_key=True,
    )
    model_id: Mapped[uuid.UUID] = mapped_column(UUIDType, primary_key=True)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[VectorValue] = mapped_column(Vector(), nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class BudgetPeriod(Base):
    __tablename__ = "budget_periods"
    __table_args__ = (
        UniqueConstraint("kind", "period_start", "currency"),
        CheckConstraint("kind IN ('day','month')", name="ck_budget_kind"),
        CheckConstraint("limit_amount >= 0", name="ck_budget_limit"),
        CheckConstraint("reserved_amount >= 0", name="ck_budget_reserved"),
        CheckConstraint("spent_amount >= 0", name="ck_budget_spent"),
        CheckConstraint("period_end > period_start", name="ck_budget_period"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    period_start: Mapped[datetime] = required_datetime()
    period_end: Mapped[datetime] = required_datetime()
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    limit_amount: Mapped[Decimal] = mapped_column(Money24_8, nullable=False)
    reserved_amount: Mapped[Decimal] = mapped_column(
        Money24_8, nullable=False, server_default=text("0")
    )
    spent_amount: Mapped[Decimal] = mapped_column(
        Money24_8, nullable=False, server_default=text("0")
    )
    created_at: Mapped[datetime] = created_at_column()


class UsageReservation(Base):
    __tablename__ = "usage_reservations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('reserved','submitted','unknown','settled','released')",
            name="ck_reservation_state",
        ),
        CheckConstraint("estimated_amount >= 0", name="ck_reservation_amount"),
        CheckConstraint(
            "day_budget_id <> month_budget_id",
            name="ck_reservation_distinct_periods",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.agent_runs.id")
    )
    tool_call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.tool_calls.id")
    )
    request_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    day_budget_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.budget_periods.id"), nullable=False
    )
    month_budget_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.budget_periods.id"), nullable=False
    )
    estimated_amount: Mapped[Decimal] = mapped_column(Money24_8, nullable=False)
    prompt_snapshot: Mapped[JsonObject | None] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class UsageLedger(Base):
    __tablename__ = "usage_ledger"
    __table_args__ = (
        CheckConstraint("fx_rate > 0", name="ck_ledger_fx_rate"),
        CheckConstraint(
            "quality IN ('estimated','reported','reconciled')",
            name="ck_ledger_quality",
        ),
        Index("ix_ledger_time", "created_at", "provider"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    reservation_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.usage_reservations.id"), nullable=False
    )
    entry_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    provider_request_id: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    native_amount: Mapped[Decimal] = mapped_column(Money24_8, nullable=False)
    native_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    budget_amount: Mapped[Decimal] = mapped_column(Money24_8, nullable=False)
    budget_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    fx_rate: Mapped[Decimal] = mapped_column(Money24_12, nullable=False)
    pricing_snapshot: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    usage: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    quality: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class Schedule(Base):
    __tablename__ = "schedules"
    __table_args__ = (
        Index(
            "ix_schedule_due",
            "next_run_at",
            postgresql_where=text("active"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    timezone: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'Asia/Shanghai'")
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    next_run_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class ScheduleOccurrence(Base):
    __tablename__ = "schedule_occurrences"
    __table_args__ = (UniqueConstraint("schedule_id", "scheduled_for"),)

    id: Mapped[uuid.UUID] = uuid_primary_key()
    schedule_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.schedules.id"), nullable=False
    )
    scheduled_for: Mapped[datetime] = required_datetime()
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType, ForeignKey("finintel.tasks.id"))
    state: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class Outbox(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_outbox_attempts"),
        Index(
            "ix_outbox_pending",
            "available_at",
            "id",
            postgresql_where=text("published_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    dedup_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    available_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )
    lease_until: Mapped[datetime | None] = optional_datetime()
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    published_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class EventCursor(Base):
    __tablename__ = "event_cursor"
    __table_args__ = (CheckConstraint("singleton", name="ck_event_cursor_singleton"),)

    singleton: Mapped[bool] = mapped_column(
        Boolean,
        primary_key=True,
        server_default=text("true"),
    )
    last_id: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    epoch: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )


class DomainEvent(Base):
    __tablename__ = "domain_events"
    __table_args__ = (CheckConstraint("event_id > 0", name="ck_domain_event_id"),)

    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    object_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    payload: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index(
            "ix_notifications_unread",
            text("created_at DESC"),
            postgresql_where=text("read_at IS NULL"),
        ),
        Index(
            "uq_notifications_active",
            "incident_key",
            unique=True,
            postgresql_where=text("resolved_at IS NULL AND incident_key IS NOT NULL"),
        ),
        Index("ix_notifications_changed", "changed_at", "id"),
        CheckConstraint("revision > 0 AND occurrences > 0", name="ck_notifications_counts"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    dedup_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    object_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    read_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()
    incident_key: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, server_default="LEGACY")
    target: Mapped[str] = mapped_column(Text, server_default="system")
    platform: Mapped[str | None] = mapped_column(Text)
    occurrences: Mapped[int] = mapped_column(BigInteger, server_default="1")
    revision: Mapped[int] = mapped_column(BigInteger, server_default="1")
    last_seen_at: Mapped[datetime] = created_at_column()
    changed_at: Mapped[datetime] = created_at_column()
    resolved_at: Mapped[datetime | None] = optional_datetime()
    resolution: Mapped[str | None] = mapped_column(Text)


class NotificationEvidence(Base):
    """同一次异常内的证据去重。仅保存摘要，不存来源内容。"""

    __tablename__ = "notification_evidence"

    notification_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.notifications.id"), primary_key=True
    )
    evidence_digest: Mapped[str] = mapped_column(CHAR(64), primary_key=True)


class NoticeObservation(Base):
    """采集与处理服务提交的脱敏业务观察，按来源键更新。"""

    __tablename__ = "notice_observations"
    __table_args__ = (
        Index("ix_notice_observations_time", "observed_at"),
        CheckConstraint("jsonb_typeof(data) = 'object'", name="ck_notice_observations_object"),
    )

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    data: Mapped[JsonObject] = mapped_column(JSONB)
    observed_at: Mapped[datetime] = required_datetime()


class Setting(Base):
    __tablename__ = "settings"

    id: Mapped[uuid.UUID] = uuid_primary_key()
    key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    value: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )
    created_at: Mapped[datetime] = created_at_column()


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = uuid_primary_key()
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    object_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    changes: Mapped[JsonObject] = empty_json_object()
    created_at: Mapped[datetime] = created_at_column()


class BackupRun(Base):
    __tablename__ = "backup_runs"
    __table_args__ = (CheckConstraint("kind IN ('backup','restore')", name="ck_backup_kind"),)

    id: Mapped[uuid.UUID] = uuid_primary_key()
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[JsonObject] = empty_json_object()
    finished_at: Mapped[datetime | None] = optional_datetime()
    created_at: Mapped[datetime] = created_at_column()


class VersionEvidence(Base):
    __tablename__ = "version_evidence"
    __table_args__ = (CheckConstraint("position >= 0", name="ck_version_evidence_position"),)

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    evidence_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.evidence.id"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)


class StageReuse(Base):
    __tablename__ = "stage_reuse"
    __table_args__ = (
        Index(
            "uq_stage_reuse",
            "stage",
            "input_signature",
            "config_signature",
            unique=True,
            postgresql_where=text("active"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    stage: Mapped[str] = mapped_column(Text, nullable=False)
    input_signature: Mapped[str] = mapped_column(Text, nullable=False)
    config_signature: Mapped[str] = mapped_column(Text, nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.document_versions.id"), nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at_column()


class ExportRun(Base):
    __tablename__ = "export_runs"
    __table_args__ = (Index("ix_export_expiry", "expires_at"),)

    id: Mapped[uuid.UUID] = uuid_primary_key()
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.tasks.id"), nullable=False, unique=True
    )
    manifest: Mapped[JsonObject] = mapped_column(JSONB, nullable=False)
    relative_path: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = optional_datetime()
    state: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class ResourceRevision(Base):
    __tablename__ = "resource_revisions"
    __table_args__ = (CheckConstraint("revision >= 0", name="ck_resource_revision"),)

    resource_type: Mapped[str] = mapped_column(Text, primary_key=True)
    resource_key: Mapped[str] = mapped_column(Text, primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )


class ApiIdempotency(Base):
    __tablename__ = "api_idempotency"
    __table_args__ = (
        CheckConstraint(
            "(response_status IS NULL) = (response_body IS NULL)",
            name="ck_idempotency_response_pair",
        ),
        Index("ix_api_idempotency_expiry", "expires_at"),
    )

    actor_scope: Mapped[str] = mapped_column(Text, primary_key=True)
    operation_id: Mapped[str] = mapped_column(Text, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(Text, primary_key=True)
    request_digest: Mapped[str] = mapped_column(Text, nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[JsonObject | None] = mapped_column(JSONB)
    location: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = required_datetime()
    created_at: Mapped[datetime] = created_at_column()


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"

    id: Mapped[uuid.UUID] = uuid_primary_key()
    workflow_key: Mapped[str] = mapped_column(Text, nullable=False)
    workflow_version: Mapped[str] = mapped_column(Text, nullable=False)
    scope_key: Mapped[str] = mapped_column(Text, nullable=False)
    run_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[JsonObject] = empty_json_object()
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )


class WorkflowBarrier(Base):
    __tablename__ = "workflow_barriers"
    __table_args__ = (
        UniqueConstraint("workflow_run_id", "barrier_key"),
        UniqueConstraint(
            "id",
            "workflow_run_id",
            name="uq_barriers_id_workflow_run",
        ),
        CheckConstraint(
            "released_at IS NULL OR sealed",
            name="ck_barrier_release_requires_seal",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.workflow_runs.id"), nullable=False
    )
    barrier_key: Mapped[str] = mapped_column(Text, nullable=False)
    sealed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    deadline_at: Mapped[datetime | None] = optional_datetime()
    coverage_manifest: Mapped[JsonObject] = empty_json_object()
    released_at: Mapped[datetime | None] = optional_datetime()


class WorkflowBarrierMember(Base):
    __tablename__ = "workflow_barrier_members"
    __table_args__ = (
        UniqueConstraint("barrier_id", "position"),
        CheckConstraint("position >= 0", name="ck_barrier_member_position"),
        ForeignKeyConstraint(
            ("barrier_id", "workflow_run_id"),
            (
                "finintel.workflow_barriers.id",
                "finintel.workflow_barriers.workflow_run_id",
            ),
        ),
        ForeignKeyConstraint(
            ("task_id", "workflow_run_id"),
            ("finintel.tasks.id", "finintel.tasks.workflow_run_id"),
        ),
    )

    barrier_id: Mapped[uuid.UUID] = mapped_column(UUIDType, primary_key=True)
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    task_id: Mapped[uuid.UUID] = mapped_column(UUIDType, primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'required'"))
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class RuntimeSlot(Base):
    __tablename__ = "runtime_slots"
    __table_args__ = (
        CheckConstraint("slot_no >= 0", name="ck_runtime_slot_no"),
        CheckConstraint("fence >= 0", name="ck_runtime_slot_fence"),
    )

    scope_key: Mapped[str] = mapped_column(Text, primary_key=True)
    slot_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.task_attempts.id")
    )
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    expires_at: Mapped[datetime | None] = optional_datetime()


__all__ = [
    "ApiIdempotency",
    "AuditLog",
    "BackupRun",
    "BudgetPeriod",
    "ChunkEmbedding",
    "Conversation",
    "DomainEvent",
    "EmbeddingModel",
    "EventCursor",
    "ExportRun",
    "Message",
    "NoticeObservation",
    "Notification",
    "NotificationEvidence",
    "Outbox",
    "Report",
    "ResearchRun",
    "ResourceRevision",
    "RuntimeSlot",
    "Schedule",
    "ScheduleOccurrence",
    "SearchChunk",
    "Setting",
    "StageReuse",
    "UsageLedger",
    "UsageReservation",
    "VersionEvidence",
    "WorkflowBarrier",
    "WorkflowBarrierMember",
    "WorkflowRun",
]
