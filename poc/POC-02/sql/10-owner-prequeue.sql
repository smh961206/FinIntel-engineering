\set ON_ERROR_STOP on
SET ROLE finintel_owner;

CREATE SCHEMA procrastinate AUTHORIZATION finintel_owner;
CREATE SCHEMA poc02_probe AUTHORIZATION finintel_owner;

CREATE TABLE poc02_probe.task_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    marker text NOT NULL,
    task_id uuid,
    dispatch_generation bigint,
    event_type text NOT NULL,
    worker_name text,
    fence bigint,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    detail jsonb NOT NULL DEFAULT '{}'
);

CREATE INDEX ix_poc02_task_events_marker
    ON poc02_probe.task_events(marker, observed_at, id);
