"""增加词库草稿丢弃状态，保留历史快照。"""

from alembic import op

revision = "m103_0002"
down_revision = "m301_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_glossary_state", "glossary_versions", schema="finintel")
    op.create_check_constraint(
        "ck_glossary_state",
        "glossary_versions",
        "state IN ('draft','published','retired','discarded')",
        schema="finintel",
    )


def downgrade() -> None:
    # 先验证旧约束，已有丢弃记录时由数据库拒绝，绝不改写历史。
    op.drop_constraint("ck_glossary_state", "glossary_versions", schema="finintel")
    op.create_check_constraint(
        "ck_glossary_state",
        "glossary_versions",
        "state IN ('draft','published','retired')",
        schema="finintel",
    )
