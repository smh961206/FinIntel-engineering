"""Bootstrap extensions and the single FinIntel schema."""

from __future__ import annotations

from alembic import op

revision = "m002_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # pgvector requires a cluster administrator. The reviewed empty-database
    # bootstrap installs extensions and then hands DDL ownership to the
    # migration role; never grant SUPERUSER to make this migration pass.
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')
               OR NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')
            THEN
                RAISE EXCEPTION
                    'cluster bootstrap must install vector and pg_trgm extensions';
            END IF;
        END
        $$;
        """
    )
    op.execute("CREATE SCHEMA IF NOT EXISTS finintel")
    op.execute("SET LOCAL search_path TO finintel, public")


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
