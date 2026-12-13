-- Reviewed DDL-01 .. DDL-05 remediation applied to runtime extension V0.5.
SET LOCAL search_path TO finintel, public;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM task_attempts
        WHERE state = 'RUNNING'
          AND (heartbeat_at IS NULL OR lease_expires_at IS NULL)
    ) THEN
        RAISE EXCEPTION
            'DDL-01 preflight failed: RUNNING attempt without heartbeat/lease';
    END IF;
    IF EXISTS (
        SELECT 1 FROM task_attempts
        WHERE state NOT IN (
            'RUNNING','SUCCEEDED','FAILED','LOST','CANCELLED','ABORTED'
        )
    ) THEN
        RAISE EXCEPTION
            'DDL-02 preflight failed: unsupported task_attempt state';
    END IF;
    IF EXISTS (
        SELECT 1 FROM workflow_barriers
        WHERE released_at IS NOT NULL AND NOT sealed
    ) THEN
        RAISE EXCEPTION
            'DDL-03 preflight failed: released barrier was not sealed';
    END IF;
    IF EXISTS (
        SELECT 1
        FROM workflow_barriers AS barrier
        CROSS JOIN LATERAL unnest(barrier.expected_task_ids) AS expected(task_id)
        LEFT JOIN tasks
          ON tasks.id = expected.task_id
         AND tasks.workflow_run_id = barrier.workflow_run_id
        WHERE tasks.id IS NULL
    ) THEN
        RAISE EXCEPTION
            'DDL-04 preflight failed: barrier member is missing or belongs to another workflow';
    END IF;
END
$$;

ALTER TABLE task_attempts
    ADD CONSTRAINT ck_attempt_state
        CHECK (state IN ('RUNNING','SUCCEEDED','FAILED','LOST','CANCELLED','ABORTED')),
    ADD CONSTRAINT ck_attempt_running_has_lease
        CHECK (
            state <> 'RUNNING'
            OR (heartbeat_at IS NOT NULL AND lease_expires_at IS NOT NULL)
        );

ALTER TABLE workflow_barriers
    ADD CONSTRAINT uq_barriers_id_workflow_run UNIQUE (id, workflow_run_id),
    ADD CONSTRAINT ck_barrier_release_requires_seal
        CHECK (released_at IS NULL OR sealed);

ALTER TABLE tasks
    ADD CONSTRAINT uq_tasks_id_workflow_run UNIQUE (id, workflow_run_id);

CREATE TABLE workflow_barrier_members (
    barrier_id uuid NOT NULL,
    workflow_run_id uuid NOT NULL,
    task_id uuid NOT NULL,
    role text NOT NULL DEFAULT 'required',
    position integer NOT NULL CHECK (position >= 0),
    PRIMARY KEY (barrier_id, task_id),
    UNIQUE (barrier_id, position),
    FOREIGN KEY (barrier_id, workflow_run_id)
        REFERENCES workflow_barriers(id, workflow_run_id),
    FOREIGN KEY (task_id, workflow_run_id)
        REFERENCES tasks(id, workflow_run_id)
);

INSERT INTO workflow_barrier_members(
    barrier_id, workflow_run_id, task_id, role, position
)
SELECT
    barrier.id,
    barrier.workflow_run_id,
    expected.task_id,
    'required',
    (expected.position - 1)::integer
FROM workflow_barriers AS barrier
CROSS JOIN LATERAL unnest(barrier.expected_task_ids)
    WITH ORDINALITY AS expected(task_id, position)
ON CONFLICT DO NOTHING;

ALTER TABLE workflow_barriers DROP COLUMN expected_task_ids;

ALTER TABLE task_dependencies
    ADD COLUMN join_policy text NOT NULL DEFAULT 'success'
        CHECK (join_policy IN ('success','terminal_available','finally'));

CREATE TABLE task_dispatch_generations (
    task_id uuid NOT NULL REFERENCES tasks(id),
    dispatch_generation bigint NOT NULL CHECK (dispatch_generation >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (task_id, dispatch_generation)
);

INSERT INTO task_dispatch_generations(task_id, dispatch_generation)
SELECT id, dispatch_generation FROM tasks
ON CONFLICT DO NOTHING;

INSERT INTO task_dispatch_generations(task_id, dispatch_generation)
SELECT task_id, dispatch_generation FROM task_attempts
ON CONFLICT DO NOTHING;

ALTER TABLE task_attempts
    ADD CONSTRAINT fk_attempt_dispatch_generation
        FOREIGN KEY (task_id, dispatch_generation)
        REFERENCES task_dispatch_generations(task_id, dispatch_generation);

CREATE FUNCTION reject_immutable_history_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'immutable historical row cannot be changed'
        USING ERRCODE = 'integrity_constraint_violation';
END
$$;

CREATE TRIGGER trg_publication_versions_immutable
BEFORE UPDATE OR DELETE ON publication_versions
FOR EACH ROW EXECUTE FUNCTION reject_immutable_history_mutation();

CREATE TRIGGER trg_document_versions_immutable
BEFORE UPDATE OR DELETE ON document_versions
FOR EACH ROW EXECUTE FUNCTION reject_immutable_history_mutation();

CREATE TRIGGER trg_source_anchors_immutable
BEFORE UPDATE OR DELETE ON source_anchors
FOR EACH ROW EXECUTE FUNCTION reject_immutable_history_mutation();

CREATE TRIGGER trg_version_citations_immutable
BEFORE UPDATE OR DELETE ON version_citations
FOR EACH ROW EXECUTE FUNCTION reject_immutable_history_mutation();

CREATE TRIGGER trg_evidence_immutable
BEFORE UPDATE OR DELETE ON evidence
FOR EACH ROW EXECUTE FUNCTION reject_immutable_history_mutation();

CREATE TRIGGER trg_usage_ledger_immutable
BEFORE UPDATE OR DELETE ON usage_ledger
FOR EACH ROW EXECUTE FUNCTION reject_immutable_history_mutation();

CREATE TRIGGER trg_version_evidence_immutable
BEFORE UPDATE OR DELETE ON version_evidence
FOR EACH ROW EXECUTE FUNCTION reject_immutable_history_mutation();

CREATE FUNCTION register_task_dispatch_generation()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = finintel, pg_catalog
AS $$
BEGIN
    INSERT INTO finintel.task_dispatch_generations(task_id, dispatch_generation)
    VALUES (NEW.id, NEW.dispatch_generation)
    ON CONFLICT DO NOTHING;
    RETURN NEW;
END
$$;

CREATE TRIGGER trg_task_register_dispatch_generation
AFTER INSERT OR UPDATE OF dispatch_generation ON tasks
FOR EACH ROW EXECUTE FUNCTION register_task_dispatch_generation();

CREATE FUNCTION reject_task_dependency_cycle()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = finintel, pg_catalog
AS $$
BEGIN
    IF EXISTS (
        WITH RECURSIVE dependencies(task_id) AS (
            SELECT NEW.depends_on_id
            UNION
            SELECT edge.depends_on_id
            FROM finintel.task_dependencies AS edge
            JOIN dependencies
              ON edge.task_id = dependencies.task_id
        )
        SELECT 1 FROM dependencies WHERE task_id = NEW.task_id
    ) THEN
        RAISE EXCEPTION 'task dependency cycle'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER trg_task_dependency_no_cycle
BEFORE INSERT OR UPDATE ON task_dependencies
FOR EACH ROW EXECUTE FUNCTION reject_task_dependency_cycle();

CREATE FUNCTION reject_media_blob_hard_delete()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'media blob rows are tombstones and cannot be hard-deleted'
        USING ERRCODE = 'integrity_constraint_violation';
END
$$;

CREATE TRIGGER trg_media_blob_no_hard_delete
BEFORE DELETE ON media_blobs
FOR EACH ROW EXECUTE FUNCTION reject_media_blob_hard_delete();
