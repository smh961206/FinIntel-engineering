"""ADR-039：平台账号长期绑定和活动扫码会话唯一性。"""

from alembic import op

revision = "m101_0002"
down_revision = "m101_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE finintel.platform_accounts
            ADD platform_user_id text,
            ADD web_rid text,
            ADD room_binding_state text NOT NULL DEFAULT 'UNRESOLVED',
            ADD room_id_source text,
            ADD room_checked_at timestamptz,
            ADD room_error_code text,
            ADD room_binding_revision bigint NOT NULL DEFAULT 0,
            ADD CONSTRAINT ck_room_platform CHECK (
                (room_id IS NULL OR (platform='bilibili' AND room_id ~ '^[1-9][0-9]*$'))
                AND (platform_user_id IS NULL OR (platform='douyin'
                    AND platform_user_id ~ '^[1-9][0-9]*$'))
                AND (web_rid IS NULL OR (platform='douyin' AND web_rid ~ '^[0-9]+$'))
            ),
            ADD CONSTRAINT ck_room_state CHECK (
                room_binding_revision >= 0 AND room_binding_state IN
                    ('UNRESOLVED','RESOLVING','VERIFIED','UNKNOWN','INVALID','CONFLICT')
                AND (room_binding_state <> 'VERIFIED' OR room_id IS NOT NULL
                    OR (web_rid IS NOT NULL AND platform_user_id IS NOT NULL))
            );
        CREATE UNIQUE INDEX uq_auth_active_platform ON finintel.auth_sessions(platform)
            WHERE state IN ('pending','scanned');
    """)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE finintel.platform_accounts IN ACCESS EXCLUSIVE MODE;
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM finintel.platform_accounts
                WHERE room_binding_revision <> 0 OR room_binding_state <> 'UNRESOLVED'
                    OR platform_user_id IS NOT NULL OR web_rid IS NOT NULL
                    OR room_id_source IS NOT NULL OR room_checked_at IS NOT NULL
                    OR room_error_code IS NOT NULL) THEN
                RAISE EXCEPTION 'cannot discard binding metadata';
            END IF;
        END $$;
        DROP INDEX finintel.uq_auth_active_platform;
        ALTER TABLE finintel.platform_accounts
            DROP COLUMN platform_user_id, DROP COLUMN web_rid, DROP COLUMN room_binding_state,
            DROP COLUMN room_id_source, DROP COLUMN room_checked_at, DROP COLUMN room_error_code,
            DROP COLUMN room_binding_revision;
    """)
