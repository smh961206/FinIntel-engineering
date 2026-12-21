"""按平台账号隔离活动场次及录制租约，迁移旧租约的账号归属。"""

import sqlalchemy as sa
from alembic import op

revision = "m102_0003"
down_revision = "m101_0005"
branch_labels = None
depends_on = None


def _open_index(column: str) -> None:
    op.create_index(
        "uq_open_live_session",
        "live_sessions",
        [column],
        unique=True,
        schema="finintel",
        postgresql_where=sa.text("state IN ('ACTIVE','SUSPECT_END','FINALIZING')"),
    )


def upgrade() -> None:
    op.add_column("recording_leases", sa.Column("account_id", sa.Uuid()), schema="finintel")
    op.execute("""
        UPDATE finintel.recording_leases AS lease
        SET account_id = live.account_id
        FROM finintel.live_sessions AS live
        WHERE live.id = lease.session_id AND live.creator_id = lease.creator_id
    """)
    op.alter_column("recording_leases", "account_id", nullable=False, schema="finintel")
    op.create_unique_constraint(
        "live_sessions_id_account_id_key", "live_sessions", ["id", "account_id"], schema="finintel"
    )
    op.create_foreign_key(
        "recording_leases_session_account_fkey",
        "recording_leases",
        "live_sessions",
        ["session_id", "account_id"],
        ["id", "account_id"],
        source_schema="finintel",
        referent_schema="finintel",
    )
    op.create_unique_constraint(
        "recording_leases_account_id_key", "recording_leases", ["account_id"], schema="finintel"
    )
    op.drop_constraint(
        "recording_leases_creator_id_key", "recording_leases", type_="unique", schema="finintel"
    )
    op.drop_index("uq_open_live_session", table_name="live_sessions", schema="finintel")
    _open_index("account_id")


def downgrade() -> None:
    # 双路录制或双租约存在时原唯一约束会拒绝降级，保留历史录制数据。
    op.create_unique_constraint(
        "recording_leases_creator_id_key", "recording_leases", ["creator_id"], schema="finintel"
    )
    op.drop_index("uq_open_live_session", table_name="live_sessions", schema="finintel")
    _open_index("creator_id")
    op.drop_constraint(
        "recording_leases_account_id_key", "recording_leases", type_="unique", schema="finintel"
    )
    op.drop_constraint(
        "recording_leases_session_account_fkey",
        "recording_leases",
        type_="foreignkey",
        schema="finintel",
    )
    op.drop_constraint(
        "live_sessions_id_account_id_key", "live_sessions", type_="unique", schema="finintel"
    )
    op.drop_column("recording_leases", "account_id", schema="finintel")
