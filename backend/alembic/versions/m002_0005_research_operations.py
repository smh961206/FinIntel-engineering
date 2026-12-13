"""Create research, search, budget, scheduling and operations tables."""

from __future__ import annotations

from alembic import op

from finintel.db.migration_sql_loader import create_table_sql

revision = "m002_0005"
down_revision = "m002_0004"
branch_labels = None
depends_on = None

TABLES = (
    "conversations",
    "messages",
    "research_runs",
    "reports",
    "search_chunks",
    "embedding_models",
    "chunk_embeddings",
    "budget_periods",
    "usage_reservations",
    "usage_ledger",
    "schedules",
    "schedule_occurrences",
    "outbox",
    "event_cursor",
    "domain_events",
    "notifications",
    "settings",
    "audit_log",
    "backup_runs",
    "version_evidence",
    "stage_reuse",
    "export_runs",
)


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO finintel, public")
    op.execute(create_table_sql(TABLES))


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
