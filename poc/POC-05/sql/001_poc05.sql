CREATE SCHEMA IF NOT EXISTS poc05;
SET search_path TO poc05, public;

CREATE TABLE creators (
    id uuid PRIMARY KEY,
    display_name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE contents (
    id uuid PRIMARY KEY,
    creator_id uuid NOT NULL REFERENCES creators(id),
    kind text NOT NULL,
    title text NOT NULL,
    merged_into_id uuid,
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, creator_id),
    FOREIGN KEY (merged_into_id, creator_id) REFERENCES contents(id, creator_id),
    CHECK (merged_into_id IS NULL OR merged_into_id <> id)
);

CREATE TABLE publications (
    id uuid PRIMARY KEY,
    creator_id uuid NOT NULL,
    content_id uuid NOT NULL,
    platform text NOT NULL,
    external_id text NOT NULL,
    title text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (platform, external_id),
    FOREIGN KEY (content_id, creator_id) REFERENCES contents(id, creator_id)
);

CREATE TABLE fingerprints (
    id bigserial PRIMARY KEY,
    content_id uuid NOT NULL REFERENCES contents(id),
    algorithm text NOT NULL,
    algorithm_version text NOT NULL,
    value text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (content_id, algorithm, algorithm_version, value)
);

CREATE TABLE dedup_reviews (
    id uuid PRIMARY KEY,
    creator_id uuid NOT NULL REFERENCES creators(id),
    left_id uuid NOT NULL REFERENCES contents(id),
    right_id uuid NOT NULL REFERENCES contents(id),
    algorithm_version text NOT NULL,
    signals jsonb NOT NULL,
    state text NOT NULL CHECK (state IN ('PENDING', 'CONFIRMED', 'REJECTED')),
    resolved_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (left_id < right_id),
    UNIQUE (left_id, right_id, algorithm_version)
);

CREATE TABLE merge_operations (
    id uuid PRIMARY KEY,
    review_id uuid REFERENCES dedup_reviews(id),
    source_id uuid NOT NULL REFERENCES contents(id),
    target_id uuid NOT NULL REFERENCES contents(id),
    operation text NOT NULL CHECK (operation IN ('merge', 'split')),
    reverse_of uuid REFERENCES merge_operations(id),
    before_after jsonb NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (source_id <> target_id)
);

CREATE TABLE stage_intents (
    id uuid PRIMARY KEY,
    stage text NOT NULL,
    input_kind text NOT NULL,
    input_signature text NOT NULL,
    config_signature text NOT NULL,
    state text NOT NULL DEFAULT 'QUEUED',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (stage, input_kind, input_signature, config_signature)
);

CREATE TABLE content_stage_reuses (
    content_id uuid NOT NULL REFERENCES contents(id),
    stage_intent_id uuid NOT NULL REFERENCES stage_intents(id),
    reuse_scope text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (content_id, stage_intent_id, reuse_scope)
);

CREATE TABLE external_refs (
    id uuid PRIMARY KEY,
    content_id uuid NOT NULL REFERENCES contents(id),
    reference_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX publications_content_idx ON publications(content_id);
CREATE INDEX merge_operations_source_idx ON merge_operations(source_id);
CREATE INDEX external_refs_content_idx ON external_refs(content_id);
