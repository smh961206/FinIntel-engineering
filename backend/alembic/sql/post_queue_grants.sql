-- Run as finintel_owner after Alembic and the Procrastinate official schema.
SET ROLE finintel_owner;

GRANT USAGE ON SCHEMA finintel, procrastinate
    TO finintel_app, finintel_backup;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA finintel
    TO finintel_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA finintel
    TO finintel_app;

-- The general application may reference credentials but must never read the
-- ciphertext column. Collector code may write encrypted values through the
-- same minimum DML grant without exposing them on normal reads.
REVOKE ALL PRIVILEGES ON TABLE finintel.platform_credentials FROM finintel_app;
GRANT SELECT (
    id, platform, key_id, state, checked_at, revoked_at, created_at
) ON finintel.platform_credentials TO finintel_app;
GRANT INSERT (
    id, platform, ciphertext, key_id, state, checked_at, revoked_at, created_at
) ON finintel.platform_credentials TO finintel_app;
GRANT UPDATE (
    key_id, state, checked_at, revoked_at
) ON finintel.platform_credentials TO finintel_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA procrastinate
    TO finintel_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA procrastinate
    TO finintel_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA procrastinate TO finintel_app;

GRANT SELECT ON ALL TABLES IN SCHEMA finintel TO finintel_backup;
GRANT SELECT ON ALL TABLES IN SCHEMA procrastinate TO finintel_backup;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA finintel TO finintel_backup;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA procrastinate TO finintel_backup;

DO $$
BEGIN
    IF to_regclass('finintel.alembic_version') IS NOT NULL THEN
        REVOKE INSERT, UPDATE, DELETE, TRUNCATE
            ON finintel.alembic_version FROM finintel_app;
    END IF;
END
$$;

ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA finintel
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO finintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA finintel
    GRANT USAGE, SELECT ON SEQUENCES TO finintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA finintel
    GRANT SELECT ON TABLES TO finintel_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA finintel
    GRANT SELECT ON SEQUENCES TO finintel_backup;

ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA procrastinate
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO finintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA procrastinate
    GRANT USAGE, SELECT ON SEQUENCES TO finintel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA procrastinate
    GRANT SELECT ON TABLES TO finintel_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE finintel_owner IN SCHEMA procrastinate
    GRANT SELECT ON SEQUENCES TO finintel_backup;
