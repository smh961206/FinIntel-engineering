"""保存已核验的每场直播平台标题。历史缺失值保留为空。"""

import sqlalchemy as sa
from alembic import op

revision = "m102_0001"
down_revision = "m101_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("live_sessions", sa.Column("platform_title", sa.Text()), schema="finintel")


def downgrade() -> None:
    op.drop_column("live_sessions", "platform_title", schema="finintel")
