"""ADR-021：分离平台凭证读写和普通业务权限。"""

from alembic import op

revision = "m101_0001"
down_revision = "m003_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 登录角色由管理员预建，迁移账户无需 CREATEROLE。
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT FROM pg_roles WHERE rolname = 'finintel_collector'
                  AND rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole
                    OR rolinherit OR rolreplication OR rolbypassrls)
            ) OR EXISTS (
                SELECT FROM pg_auth_members
                WHERE 'finintel_collector'::regrole IN (roleid, member)
            ) THEN
                RAISE EXCEPTION 'invalid or missing isolated finintel_collector role';
            END IF;
        END $$;
        REVOKE ALL ON finintel.platform_credentials FROM finintel_app;
        GRANT SELECT (id, platform, key_id, state, checked_at, revoked_at, created_at)
            ON finintel.platform_credentials TO finintel_app;
        GRANT USAGE ON SCHEMA finintel TO finintel_collector;
        GRANT SELECT (id, platform, ciphertext, key_id, state, checked_at, revoked_at),
              INSERT (id, platform, ciphertext, key_id, state, checked_at),
              UPDATE (ciphertext, key_id, state, checked_at, revoked_at)
            ON finintel.platform_credentials TO finintel_collector;
    """)


def downgrade() -> None:
    op.execute("""
        REVOKE ALL ON finintel.platform_credentials FROM finintel_collector;
        REVOKE USAGE ON SCHEMA finintel FROM finintel_collector;
        GRANT INSERT (id, platform, ciphertext, key_id, state, checked_at, revoked_at, created_at),
              UPDATE (key_id, state, checked_at, revoked_at)
            ON finintel.platform_credentials TO finintel_app;
    """)
