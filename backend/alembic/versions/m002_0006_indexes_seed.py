"""Add dependency-resolving constraints, indexes and the SSE cursor seed."""

from __future__ import annotations

from alembic import op

from finintel.db.migration_sql_loader import post_table_sql

revision = "m002_0006"
down_revision = "m002_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO finintel, public")
    op.execute(post_table_sql())


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
