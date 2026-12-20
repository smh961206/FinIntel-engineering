"""财务词库的版本发布状态，保留历史快照。"""

import sqlalchemy as sa
from alembic import op

revision = "m103_0001"
down_revision = "m102_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "glossary_versions",
        sa.Column("state", sa.Text(), nullable=False, server_default="draft"),
        schema="finintel",
    )
    op.add_column(
        "glossary_versions",
        sa.Column("published_at", sa.DateTime(timezone=True)),
        schema="finintel",
    )
    op.add_column("glossary_versions", sa.Column("base_version_id", sa.Uuid()), schema="finintel")
    op.create_foreign_key(
        "fk_glossary_base_version",
        "glossary_versions",
        "glossary_versions",
        ["base_version_id"],
        ["id"],
        source_schema="finintel",
        referent_schema="finintel",
    )
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (PARTITION BY creator_id ORDER BY revision DESC) AS n
            FROM finintel.glossary_versions
        ) UPDATE finintel.glossary_versions AS v
        SET state = CASE WHEN ranked.n = 1 THEN 'published' ELSE 'retired' END
        FROM ranked WHERE ranked.id = v.id
    """)
    op.create_check_constraint(
        "ck_glossary_state",
        "glossary_versions",
        "state IN ('draft','published','retired')",
        schema="finintel",
    )
    op.create_index(
        "uq_glossary_published_scope",
        "glossary_versions",
        ["creator_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
        postgresql_where=sa.text("state = 'published'"),
        schema="finintel",
    )


def downgrade() -> None:
    raise RuntimeError("已发布的词库和草稿不能安全降级为旧版最新记录语义")
