"""清除界面已隐藏且轮询已停止的账号所遗留的当前监控状态。"""

import sqlalchemy as sa
from alembic import op

revision = "m102_0002"
down_revision = "m102_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM finintel.monitor_cursors AS mc USING "
            "finintel.platform_accounts AS pa JOIN finintel.creators AS c "
            "ON c.id = pa.creator_id "
            "WHERE mc.account_id = pa.id AND mc.kind = 'live' AND "
            "(pa.archived_at IS NOT NULL OR NOT pa.live_enabled OR "
            "c.archived_at IS NOT NULL OR NOT c.active)"
        )
    )


def downgrade() -> None:
    # 删除的是已不再轮询的瞬时状态，无法从归档账号恢复时点值。
    pass
