"""增加提示词草稿丢弃状态，保留历史正文和引用。"""

from alembic import op

revision = "m301_0001"
down_revision = "m102_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("prompt_versions_state_check", "prompt_versions", schema="finintel")
    op.create_check_constraint(
        "ck_prompt_version_state",
        "prompt_versions",
        "state IN ('draft','published','retired','discarded')",
        schema="finintel",
    )


def downgrade() -> None:
    # 先验证旧约束，已有丢弃记录时由数据库拒绝，绝不改写历史。
    op.create_check_constraint(
        "prompt_versions_state_check",
        "prompt_versions",
        "state IN ('draft','published','retired')",
        schema="finintel",
    )
    op.drop_constraint("ck_prompt_version_state", "prompt_versions", schema="finintel")
