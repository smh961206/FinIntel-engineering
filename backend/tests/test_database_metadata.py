from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast

from pgvector.sqlalchemy import Vector
from sqlalchemy import CHAR, BigInteger, Computed, Numeric
from sqlalchemy.dialects.postgresql import JSONB

from finintel.db.models import Base, BudgetPeriod, ChunkEmbedding, SearchChunk, Task

BASE_TABLES = {
    "agent_prompt_versions",
    "agent_runs",
    "auth_sessions",
    "audit_log",
    "backup_runs",
    "budget_periods",
    "chunk_embeddings",
    "claims",
    "content_relations",
    "contents",
    "conversations",
    "creator_views",
    "creators",
    "dedup_reviews",
    "document_versions",
    "documents",
    "domain_events",
    "embedding_models",
    "entity_aliases",
    "event_cursor",
    "event_members",
    "evidence",
    "export_runs",
    "financial_entities",
    "financial_events",
    "fingerprints",
    "glossary_versions",
    "intelligence_items",
    "live_sessions",
    "media_artifacts",
    "media_blobs",
    "media_holds",
    "media_segments",
    "merge_operations",
    "messages",
    "monitor_cursors",
    "notifications",
    "outbox",
    "platform_accounts",
    "platform_credentials",
    "prediction_evidence",
    "prediction_results",
    "predictions",
    "prompt_templates",
    "prompt_versions",
    "provider_configs",
    "publication_versions",
    "publications",
    "recording_gaps",
    "recording_leases",
    "recording_runs",
    "reports",
    "research_runs",
    "schedule_occurrences",
    "schedules",
    "search_chunks",
    "settings",
    "source_anchors",
    "stage_reuse",
    "task_attempts",
    "task_dependencies",
    "tasks",
    "timeline_entries",
    "tool_calls",
    "transcript_segments",
    "usage_ledger",
    "usage_reservations",
    "verification_evidence",
    "verifications",
    "version_citations",
    "version_entities",
    "version_evidence",
    "version_inputs",
}

RUNTIME_TABLES = {
    "api_idempotency",
    "resource_revisions",
    "runtime_slots",
    "task_dispatch_generations",
    "workflow_barrier_members",
    "workflow_barriers",
    "workflow_runs",
}

M003_TABLES = {
    "local_sessions",
    "login_throttle",
}


M109_TABLES = {"notice_observations", "notification_evidence"}


def test_metadata_contains_base_runtime_session_and_notice_tables() -> None:
    names = {table.name for table in Base.metadata.tables.values()}
    assert len(BASE_TABLES) == 73
    assert len(RUNTIME_TABLES) == 7
    assert len(M003_TABLES) == 2
    assert names == BASE_TABLES | RUNTIME_TABLES | M003_TABLES | M109_TABLES
    assert len(names) == 84


def test_domain_types_preserve_database_precision() -> None:
    assert isinstance(Task.__table__.c.dispatch_generation.type, BigInteger)
    assert isinstance(BudgetPeriod.__table__.c.currency.type, CHAR)
    assert BudgetPeriod.__table__.c.currency.type.length == 3
    limit_type = cast(Numeric[Decimal], BudgetPeriod.__table__.c.limit_amount.type)
    assert limit_type.precision == 24
    assert limit_type.scale == 8
    assert isinstance(ChunkEmbedding.__table__.c.embedding.type, Vector)
    assert isinstance(Task.__table__.c.input_manifest.type, JSONB)


def test_search_vector_is_database_generated() -> None:
    search_vector = SearchChunk.__table__.c.search_vector
    assert isinstance(search_vector.computed, Computed)
    assert "to_tsvector" in str(search_vector.computed.sqltext)


def test_database_package_never_calls_create_all() -> None:
    package_root = Path(__file__).resolve().parents[1] / "src" / "finintel" / "db"
    for path in package_root.rglob("*.py"):
        assert "create_all" not in path.read_text(encoding="utf-8"), path
