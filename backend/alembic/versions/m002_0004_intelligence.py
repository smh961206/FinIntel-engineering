"""Create financial intelligence, evidence and prediction tables."""

from __future__ import annotations

from alembic import op

from finintel.db.migration_sql_loader import create_table_sql

revision = "m002_0004"
down_revision = "m002_0003"
branch_labels = None
depends_on = None

TABLES = (
    "financial_entities",
    "entity_aliases",
    "version_entities",
    "financial_events",
    "intelligence_items",
    "event_members",
    "claims",
    "evidence",
    "verifications",
    "verification_evidence",
    "creator_views",
    "predictions",
    "prediction_results",
    "prediction_evidence",
)


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO finintel, public")
    op.execute(create_table_sql(TABLES))


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
