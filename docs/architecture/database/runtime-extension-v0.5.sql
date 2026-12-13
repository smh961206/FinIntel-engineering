-- V0.5 PROPOSAL ONLY. Do not run against production. Base schema.sql unchanged.
-- Apply in disposable PostgreSQL 17 after base schema, convert to reviewed Alembic migration.
BEGIN;
SET LOCAL search_path TO finintel, public;
ALTER TABLE tasks ADD COLUMN dispatch_generation bigint NOT NULL DEFAULT 0 CHECK (dispatch_generation >= 0),
    ADD COLUMN control text NOT NULL DEFAULT 'none' CHECK (control IN ('none','pause_requested','paused','cancel_requested')),
    ADD COLUMN control_reason text,
    ADD COLUMN progress numeric(7,6) CHECK (progress BETWEEN 0 AND 1),
    ADD COLUMN revision bigint NOT NULL DEFAULT 0 CHECK (revision >= 0),
    ADD COLUMN rerun_of_task_id uuid REFERENCES tasks(id),
    ADD COLUMN result_manifest jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN workflow_key text,
    ADD COLUMN workflow_version text,
    ADD COLUMN deadline_at timestamptz;
ALTER TABLE task_attempts ADD COLUMN lease_expires_at timestamptz,
    ADD COLUMN dispatch_generation bigint NOT NULL DEFAULT 0 CHECK (dispatch_generation >= 0),
    ADD CONSTRAINT uq_attempt_fence UNIQUE(task_id,fence);
-- Only new runtime attempt status 'RUNNING' denotes active publish authority.
CREATE UNIQUE INDEX uq_runtime_active_attempt ON task_attempts(task_id) WHERE state='RUNNING';
ALTER TABLE outbox ADD COLUMN lease_token uuid;
ALTER TABLE event_cursor ADD COLUMN epoch uuid NOT NULL DEFAULT gen_random_uuid();
-- ETag resource-level revision independent of table names; create/update/delete same business transaction.
CREATE TABLE resource_revisions (
    resource_type text NOT NULL, resource_key text NOT NULL,
    revision bigint NOT NULL DEFAULT 0 CHECK(revision>=0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(resource_type,resource_key)
);
-- API idempotency: no raw request or secrets, use keyed request digest, stable installation actor scope.
CREATE TABLE api_idempotency (
    actor_scope text NOT NULL, operation_id text NOT NULL, idempotency_key text NOT NULL,
    request_digest text NOT NULL, response_status integer,
    response_body jsonb, location text, expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(actor_scope,operation_id,idempotency_key),
    CHECK ((response_status IS NULL) = (response_body IS NULL))
);
CREATE INDEX ix_api_idempotency_expiry ON api_idempotency(expires_at);
-- durable workflow/fanout checkpoint, scope_key = session/content/research/occurrence UUID string.
CREATE TABLE workflow_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workflow_key text NOT NULL, workflow_version text NOT NULL,
    scope_key text NOT NULL, run_key text NOT NULL UNIQUE,
    state text NOT NULL, manifest jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE tasks ADD COLUMN workflow_run_id uuid REFERENCES workflow_runs(id);
CREATE TABLE workflow_barriers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workflow_run_id uuid NOT NULL REFERENCES workflow_runs(id),
    barrier_key text NOT NULL, sealed boolean NOT NULL DEFAULT false,
    expected_task_ids uuid[] NOT NULL DEFAULT '{}',
    deadline_at timestamptz, coverage_manifest jsonb NOT NULL DEFAULT '{}',
    released_at timestamptz, UNIQUE(workflow_run_id,barrier_key)
);
-- A provider semaphore is shared across worker pools, never in-process-only.
CREATE TABLE runtime_slots (
    scope_key text NOT NULL, slot_no integer NOT NULL CHECK(slot_no>=0),
    owner_attempt_id uuid REFERENCES task_attempts(id), fence bigint NOT NULL DEFAULT 0 CHECK(fence>=0),
    expires_at timestamptz, PRIMARY KEY(scope_key,slot_no)
);
COMMIT;
