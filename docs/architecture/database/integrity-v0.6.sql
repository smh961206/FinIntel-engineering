-- FinIntel database integrity guards V0.6, PostgreSQL 17.
-- Apply after runtime-extension-v0.6.sql.
BEGIN;
SET LOCAL search_path TO finintel, public;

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

COMMIT;
