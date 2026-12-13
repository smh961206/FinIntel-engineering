"""Close reviewed runtime DDL gaps and install integrity guards."""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "m002_0008"
down_revision = "m002_0007"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "runtime-remediation-v0.6.sql"


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO finintel, public")
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
