"""ADR-061 归档保留历史账号，唯一性只约束当前绑定。"""

from alembic import op

revision = "m101_0004"
down_revision = "m101_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE finintel.platform_accounts
          ADD archived_at timestamptz,
          ADD CONSTRAINT ck_archived_account_disabled CHECK
            (archived_at IS NULL OR (NOT live_enabled AND NOT publication_enabled)),
          DROP CONSTRAINT platform_accounts_platform_external_uid_key,
          DROP CONSTRAINT platform_accounts_creator_id_platform_key;
        CREATE UNIQUE INDEX uq_current_platform_identity
          ON finintel.platform_accounts(platform,external_uid) WHERE archived_at IS NULL;
        CREATE UNIQUE INDEX uq_current_creator_platform
          ON finintel.platform_accounts(creator_id,platform) WHERE archived_at IS NULL;
    """)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE finintel.platform_accounts IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
          IF EXISTS (SELECT FROM finintel.platform_accounts WHERE archived_at IS NOT NULL)
          THEN RAISE EXCEPTION '归档账号不可直接恢复为有效绑定'; END IF;
        END $$;
        DROP INDEX finintel.uq_current_platform_identity, finintel.uq_current_creator_platform;
        ALTER TABLE finintel.platform_accounts
          DROP CONSTRAINT ck_archived_account_disabled,
          DROP COLUMN archived_at,
          ADD UNIQUE (platform,external_uid),
          ADD UNIQUE (creator_id,platform);
    """)
