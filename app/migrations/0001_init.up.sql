-- 0001_init: baseline — the app's own metadata table.
-- The schema_migrations tracking table is created by the runner itself.
-- This migration records the app version the schema was created with.
-- Reversible: the down file drops the table.

CREATE TABLE IF NOT EXISTS app_meta (
    meta_key varchar PRIMARY KEY,
    meta_value varchar NOT NULL,
    updated_at timestamp NOT NULL DEFAULT now()
);

INSERT INTO app_meta (meta_key, meta_value)
VALUES ('app_version', '7.0.0a0')
ON CONFLICT (meta_key) DO NOTHING;
