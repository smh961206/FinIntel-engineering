"""Financial entity, intelligence, evidence and prediction ORM models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from finintel.db.base import (
    Base,
    FinancialQuantity,
    JsonObject,
    UUIDType,
    created_at_column,
    empty_json_object,
    optional_datetime,
    required_datetime,
    uuid_primary_key,
)


class FinancialEntity(Base):
    __tablename__ = "financial_entities"
    __table_args__ = (UniqueConstraint("kind", "namespace", "external_key"),)

    id: Mapped[uuid.UUID] = uuid_primary_key()
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    namespace: Mapped[str] = mapped_column(Text, nullable=False)
    external_key: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[JsonObject] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = created_at_column()


class EntityAlias(Base):
    __tablename__ = "entity_aliases"
    __table_args__ = (Index("ix_entity_aliases", "alias"),)

    id: Mapped[uuid.UUID] = uuid_primary_key()
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.financial_entities.id"),
        nullable=False,
    )
    alias: Mapped[str] = mapped_column(Text, nullable=False)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class VersionEntity(Base):
    __tablename__ = "version_entities"
    __table_args__ = (Index("ix_version_entities_reverse", "entity_id", "version_id"),)

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.financial_entities.id"),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(Text, primary_key=True)


class FinancialEvent(Base):
    __tablename__ = "financial_events"
    __table_args__ = (Index("ix_event_time", text("event_at DESC")),)

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    event_at: Mapped[datetime | None] = optional_datetime()
    category: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_key: Mapped[str | None] = mapped_column(Text)


class IntelligenceItem(Base):
    __tablename__ = "intelligence_items"
    __table_args__ = (
        CheckConstraint(
            "importance IN ('S','A','B','C','D')",
            name="ck_intelligence_importance",
        ),
        Index("ix_intel_time", text("mentioned_at DESC"), "creator_id"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.creators.id"), nullable=False
    )
    category: Mapped[str] = mapped_column(Text, nullable=False)
    importance: Mapped[str] = mapped_column(Text, nullable=False)
    mentioned_at: Mapped[datetime | None] = optional_datetime()


class EventMember(Base):
    __tablename__ = "event_members"

    event_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.financial_events.version_id"),
        primary_key=True,
    )
    intelligence_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.intelligence_items.version_id"),
        primary_key=True,
    )


class Claim(Base):
    __tablename__ = "claims"

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    intelligence_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType,
        ForeignKey("finintel.intelligence_items.version_id"),
    )
    claim_type: Mapped[str] = mapped_column(Text, nullable=False)
    mentioned_at: Mapped[datetime | None] = optional_datetime()
    event_at: Mapped[datetime | None] = optional_datetime()
    data_as_of: Mapped[datetime | None] = optional_datetime()
    quantity: Mapped[Decimal | None] = mapped_column(FinancialQuantity)
    unit: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[JsonObject] = empty_json_object()


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        CheckConstraint(
            "source_level BETWEEN 1 AND 5",
            name="ck_evidence_source_level",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    tool_call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.tool_calls.id")
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime | None] = optional_datetime()
    data_as_of: Mapped[datetime | None] = optional_datetime()
    retrieved_at: Mapped[datetime] = required_datetime()
    excerpt: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[JsonObject] = empty_json_object()
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    source_level: Mapped[int | None] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = created_at_column()


class Verification(Base):
    __tablename__ = "verifications"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('as_of','retrospective')",
            name="ck_verification_mode",
        ),
        Index("ix_verification_claim", "claim_version_id", text("verified_at DESC")),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    claim_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.claims.version_id"), nullable=False
    )
    verdict: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    knowledge_cutoff: Mapped[datetime | None] = optional_datetime()
    verified_at: Mapped[datetime] = required_datetime()


class VerificationEvidence(Base):
    __tablename__ = "verification_evidence"

    verification_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.verifications.version_id"),
        primary_key=True,
    )
    evidence_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.evidence.id"),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(Text, primary_key=True)


class CreatorView(Base):
    __tablename__ = "creator_views"
    __table_args__ = (
        CheckConstraint(
            "direction IN ('bullish','bearish','neutral','unclear')",
            name="ck_creator_view_direction",
        ),
        Index(
            "ix_views_entity_time",
            "entity_id",
            text("mentioned_at DESC"),
            "creator_id",
        ),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.creators.id"), nullable=False
    )
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.financial_entities.id")
    )
    mentioned_at: Mapped[datetime | None] = optional_datetime()
    direction: Mapped[str] = mapped_column(Text, nullable=False)


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = (
        CheckConstraint(
            "window_end IS NULL OR window_start IS NULL OR window_end >= window_start",
            name="ck_prediction_window",
        ),
        Index(
            "ix_prediction_due",
            "window_end",
            postgresql_where=text("verifiable"),
        ),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    view_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.creator_views.version_id"),
        nullable=False,
    )
    target_value: Mapped[Decimal | None] = mapped_column(FinancialQuantity)
    unit: Mapped[str | None] = mapped_column(Text)
    window_start: Mapped[datetime | None] = optional_datetime()
    window_end: Mapped[datetime | None] = optional_datetime()
    conditions: Mapped[JsonObject] = empty_json_object()
    rule: Mapped[JsonObject | None] = mapped_column(JSONB)
    verifiable: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))


class PredictionResult(Base):
    __tablename__ = "prediction_results"

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    prediction_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.predictions.version_id"),
        nullable=False,
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    verified_at: Mapped[datetime] = required_datetime()
    actual_value: Mapped[Decimal | None] = mapped_column(FinancialQuantity)
    calculation: Mapped[JsonObject] = empty_json_object()


class PredictionEvidence(Base):
    __tablename__ = "prediction_evidence"

    result_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.prediction_results.version_id"),
        primary_key=True,
    )
    evidence_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.evidence.id"),
        primary_key=True,
    )


__all__ = [
    "Claim",
    "CreatorView",
    "EntityAlias",
    "EventMember",
    "Evidence",
    "FinancialEntity",
    "FinancialEvent",
    "IntelligenceItem",
    "Prediction",
    "PredictionEvidence",
    "PredictionResult",
    "Verification",
    "VerificationEvidence",
    "VersionEntity",
]
