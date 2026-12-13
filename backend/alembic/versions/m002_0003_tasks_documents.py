"""Create task, attempt, agent and versioned-document tables."""

from __future__ import annotations

from alembic import op

from finintel.db.migration_sql_loader import create_table_sql

revision = "m002_0003"
down_revision = "m002_0002"
branch_labels = None
depends_on = None

TABLES = (
    "tasks",
    "task_attempts",
    "task_dependencies",
    "media_holds",
    "agent_runs",
    "agent_prompt_versions",
    "tool_calls",
    "documents",
    "document_versions",
    "version_inputs",
    "source_anchors",
    "version_citations",
    "transcript_segments",
    "timeline_entries",
)


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO finintel, public")
    op.execute(create_table_sql(TABLES))


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
