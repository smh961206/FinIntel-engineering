"""保存每次模型请求实际发送的消息快照。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "m301_0002"
down_revision = "m103_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usage_reservations",
        sa.Column("prompt_snapshot", postgresql.JSONB(), nullable=True),
        schema="finintel",
    )


def downgrade() -> None:
    op.drop_column("usage_reservations", "prompt_snapshot", schema="finintel")
