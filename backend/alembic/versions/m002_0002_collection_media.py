"""Create identity, collection, recording and media tables."""

from __future__ import annotations

from alembic import op

from finintel.db.migration_sql_loader import create_table_sql

revision = "m002_0002"
down_revision = "m002_0001"
branch_labels = None
depends_on = None

TABLES = (
    "creators",
    "platform_credentials",
    "platform_accounts",
    "auth_sessions",
    "monitor_cursors",
    "contents",
    "publications",
    "publication_versions",
    "content_relations",
    "dedup_reviews",
    "merge_operations",
    "live_sessions",
    "recording_leases",
    "recording_runs",
    "recording_gaps",
    "media_blobs",
    "media_artifacts",
    "media_segments",
    "fingerprints",
    "provider_configs",
    "prompt_templates",
    "prompt_versions",
    "glossary_versions",
)


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO finintel, public")
    op.execute(create_table_sql(TABLES))


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
