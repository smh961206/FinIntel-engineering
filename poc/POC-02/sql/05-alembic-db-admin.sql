\set ON_ERROR_STOP on

REVOKE ALL ON DATABASE poc02_alembic FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT, CREATE ON DATABASE poc02_alembic TO finintel_owner;
GRANT CONNECT ON DATABASE poc02_alembic TO finintel_app, finintel_backup;

CREATE EXTENSION vector;
CREATE EXTENSION pg_trgm;

-- Alembic needs the target schema before it can create its version table.
-- The baseline SQL's CREATE SCHEMA IF NOT EXISTS remains harmless.
CREATE SCHEMA finintel AUTHORIZATION finintel_owner;
