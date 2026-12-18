-- 0021_token_usage — token usage aggregates from harness transcripts
-- (fix round 5, folded into v7.0.5; renumbered from 0020 because the
-- Windows guard policy took 0020 when PR #2 merged).
CREATE TABLE IF NOT EXISTS token_usage (
    node_id varchar NOT NULL REFERENCES nodes (node_id),
    harness varchar NOT NULL,
    session_id varchar NOT NULL,
    project_id varchar REFERENCES projects (project_id),
    day_epoch bigint NOT NULL,
    calls bigint NOT NULL DEFAULT 0,
    fresh bigint NOT NULL DEFAULT 0,
    cache_read bigint NOT NULL DEFAULT 0,
    cache_creation bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    created_at bigint NOT NULL,
    created_by varchar NOT NULL DEFAULT 'system',
    updated_at bigint NOT NULL,
    updated_by varchar NOT NULL DEFAULT 'system',
    PRIMARY KEY (node_id, harness, session_id, day_epoch)
);
CREATE TABLE IF NOT EXISTS token_ingest_state (
    node_id varchar NOT NULL REFERENCES nodes (node_id),
    harness varchar NOT NULL,
    path varchar NOT NULL,
    size_bytes bigint NOT NULL DEFAULT 0,
    mtime_epoch bigint NOT NULL DEFAULT 0,
    created_at bigint NOT NULL,
    created_by varchar NOT NULL DEFAULT 'system',
    updated_at bigint NOT NULL,
    updated_by varchar NOT NULL DEFAULT 'system',
    PRIMARY KEY (node_id, harness, path)
);
