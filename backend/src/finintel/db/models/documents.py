"""Versioned-document, anchor and timeline ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from finintel.db.base import (
    Base,
    JsonObject,
    UUIDType,
    created_at_column,
    empty_json_object,
    uuid_primary_key,
)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("id", "kind"),
        ForeignKeyConstraint(
            ("current_version_id", "id"),
            (
                "finintel.document_versions.id",
                "finintel.document_versions.document_id",
            ),
            name="fk_document_current_version",
            use_alter=True,
        ),
        CheckConstraint(
            "kind IN ("
            "'raw_asr','platform_caption','raw_ocr','article','transcript',"
            "'timeline','intelligence','claim','verification','view',"
            "'prediction','prediction_result','event','report','answer','note'"
            ")",
            name="ck_document_kind",
        ),
        Index("ix_documents_content", "content_id", "kind"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    content_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    created_at: Mapped[datetime] = created_at_column()


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "revision"),
        UniqueConstraint("id", "document_id"),
        ForeignKeyConstraint(
            ("parent_version_id", "document_id"),
            (
                "finintel.document_versions.id",
                "finintel.document_versions.document_id",
            ),
        ),
        CheckConstraint("revision > 0", name="ck_document_revision_positive"),
        CheckConstraint(
            "origin IN ('source','ai','human','system')",
            name="ck_document_origin",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.documents.id"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_version_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    payload: Mapped[JsonObject] = empty_json_object()
    schema_version: Mapped[str] = mapped_column(Text, nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.agent_runs.id")
    )
    change_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()


class VersionInput(Base):
    __tablename__ = "version_inputs"
    __table_args__ = (
        CheckConstraint("version_id <> input_version_id", name="ck_input_not_self"),
        Index("ix_version_inputs_reverse", "input_version_id"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    input_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(Text, primary_key=True)


class SourceAnchor(Base):
    __tablename__ = "source_anchors"
    __table_args__ = (
        CheckConstraint("part_no > 0", name="ck_anchor_part_positive"),
        CheckConstraint("start_ms >= 0", name="ck_anchor_start_nonnegative"),
        CheckConstraint(
            "end_ms IS NULL OR (start_ms IS NOT NULL AND end_ms > start_ms)",
            name="ck_anchor_ms_range",
        ),
        CheckConstraint(
            "char_end IS NULL OR (char_start IS NOT NULL AND char_end > char_start)",
            name="ck_anchor_char_range",
        ),
        Index("ix_anchors_source", "source_version_id"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    source_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.document_versions.id"), nullable=False
    )
    publication_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.publication_versions.id")
    )
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.media_artifacts.id")
    )
    media_segment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.media_segments.id")
    )
    part_no: Mapped[int | None] = mapped_column(Integer)
    start_ms: Mapped[int | None] = mapped_column(BigInteger)
    end_ms: Mapped[int | None] = mapped_column(BigInteger)
    paragraph_key: Mapped[str | None] = mapped_column(Text)
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    precision: Mapped[str] = mapped_column(Text, nullable=False)
    quote_text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class VersionCitation(Base):
    __tablename__ = "version_citations"
    __table_args__ = (
        CheckConstraint("position >= 0", name="ck_citation_position"),
        Index("ix_citations_anchor", "anchor_id"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        primary_key=True,
    )
    anchor_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.source_anchors.id"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"
    __table_args__ = (
        UniqueConstraint("raw_document_id"),
        UniqueConstraint("corrected_document_id"),
        UniqueConstraint("content_id", "part_no", "sequence_no"),
        CheckConstraint("part_no > 0", name="ck_transcript_part_positive"),
        CheckConstraint("sequence_no >= 0", name="ck_transcript_sequence"),
        CheckConstraint("start_ms >= 0", name="ck_transcript_start"),
        CheckConstraint("end_ms > start_ms", name="ck_transcript_end"),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    content_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.contents.id"), nullable=False
    )
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.media_artifacts.id")
    )
    raw_document_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("finintel.documents.id"), nullable=False
    )
    corrected_document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.documents.id")
    )
    part_no: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    sequence_no: Mapped[int] = mapped_column(BigInteger, nullable=False)
    start_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    end_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    precision: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class TimelineEntry(Base):
    __tablename__ = "timeline_entries"
    __table_args__ = (
        UniqueConstraint("timeline_version_id", "entry_key"),
        UniqueConstraint("timeline_version_id", "position"),
        CheckConstraint("position >= 0", name="ck_timeline_position"),
        CheckConstraint("start_ms >= 0", name="ck_timeline_start"),
        CheckConstraint(
            "end_ms IS NULL OR (start_ms IS NOT NULL AND end_ms > start_ms)",
            name="ck_timeline_range",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    timeline_version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("finintel.document_versions.id"),
        nullable=False,
    )
    entry_key: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    part_no: Mapped[int | None] = mapped_column(Integer)
    start_ms: Mapped[int | None] = mapped_column(BigInteger)
    end_ms: Mapped[int | None] = mapped_column(BigInteger)
    anchor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("finintel.source_anchors.id")
    )
    heading: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


__all__ = [
    "Document",
    "DocumentVersion",
    "SourceAnchor",
    "TimelineEntry",
    "TranscriptSegment",
    "VersionCitation",
    "VersionInput",
]
