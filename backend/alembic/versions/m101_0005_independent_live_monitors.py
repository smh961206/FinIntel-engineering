"""允许同一博主的不同平台账号独立开启直播监控。"""

import sqlalchemy as sa
from alembic import op

revision = "m101_0005"
down_revision = "m103_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("uq_creator_live_platform", table_name="platform_accounts", schema="finintel")


def downgrade() -> None:
    op.create_index(
        "uq_creator_live_platform",
        "platform_accounts",
        ["creator_id"],
        unique=True,
        schema="finintel",
        postgresql_where=sa.text("live_enabled"),
    )
