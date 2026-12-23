-- 0009_import_receipts — the .history/ → DB import receipt (Phase 9).
--
-- The import is one-time only (Layer 3 Q2, DECIDED in part). The receipt is
-- the enforcement: one row per project (UNIQUE on project_id), written in
-- the same transaction as the import itself, so a second import for the
-- same project is refused by the code and by the constraint. A restore
-- from the mandatory backup (decision #6) returns the DB to the state at
-- backup time — which predates the import — so the receipt is gone and a
-- re-import is possible after a restore. That is the defined rollback path.
--
-- The receipt records what the import did, so the operator can audit it
-- without re-reading the files: per-table counts, the tasks/rows skipped
-- (with reasons), the required artifacts that were missing, the files
-- that did not match any artifact, and the backup manifest it required.
-- The import itself lives in workflow_app/history_import.py; this table is
-- its receipt, not a workflow-state table. Like `scenarios` (0008), it is
-- a build table and is not in the DBML.
CREATE TABLE import_receipts (
    receipt_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id varchar NOT NULL UNIQUE,
    history_path varchar NOT NULL,
    backup_path varchar NOT NULL,
    backup_manifest_sha varchar,
    counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    skipped jsonb NOT NULL DEFAULT '[]'::jsonb,
    missing jsonb NOT NULL DEFAULT '[]'::jsonb,
    unmatched_files jsonb NOT NULL DEFAULT '[]'::jsonb,
    status varchar NOT NULL DEFAULT 'completed',
    created_at timestamp NOT NULL DEFAULT now()
);
