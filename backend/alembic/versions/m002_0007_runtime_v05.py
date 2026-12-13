"""Apply the reviewed POC runtime extension as an upgradeable baseline."""

from __future__ import annotations

from alembic import op

from finintel.db.migration_sql_loader import runtime_v05_sql

revision = "m002_0007"
down_revision = "m002_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(runtime_v05_sql())


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
