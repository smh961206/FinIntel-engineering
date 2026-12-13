"""Add persistent local sessions and login throttling."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "m003_0001"
down_revision = "m002_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "local_sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("token_key_id", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("csrf_hash", sa.LargeBinary(), nullable=False),
        sa.Column("authenticated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "password_authenticated",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("idle_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("absolute_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "idle_expires_at <= absolute_expires_at",
            name="ck_local_session_time_order",
        ),
        sa.ForeignKeyConstraint(
            ["replaced_by_id"],
            ["finintel.local_sessions.id"],
            name="local_sessions_replaced_by_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="local_sessions_pkey"),
        schema="finintel",
    )
    op.create_index(
        "ux_local_sessions_token_hash",
        "local_sessions",
        ["token_hash"],
        unique=True,
        schema="finintel",
    )
    op.create_index(
        "ix_local_sessions_active_expiry",
        "local_sessions",
        ["idle_expires_at"],
        unique=False,
        schema="finintel",
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "login_throttle",
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("failure_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("scope = 'local'", name="ck_login_throttle_local_scope"),
        sa.CheckConstraint("failure_count >= 0", name="ck_login_throttle_count"),
        sa.PrimaryKeyConstraint("scope", name="login_throttle_pkey"),
        schema="finintel",
    )


def downgrade() -> None:
    raise RuntimeError("forward-only migration; restore a verified backup to roll back")
