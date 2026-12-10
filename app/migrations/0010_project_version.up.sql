-- 0010_project_version — the project's harness and applied workflow version (v7.0.1).
--
-- `harness` records which harness the project uses (claude or codex), set by
-- `init --harness` at adoption. The app uses it to pick the spawn adapter
-- and the hook adapter for the project's workers.
--
-- `workflow_version` records the workflow version the project is on:
-- NULL means pre-v7 — the project was registered but its history has not
-- been migrated yet (the `migrate` command's pre-v7 path). A version string
-- (e.g. '7.0.1') means post-v7 — the project is on v7 at that version, and
-- `migrate` takes the post-v7 path (replace the static files via the
-- manifest). `init` sets it to the current app version for a fresh project
-- (no .history/ in the project dir); for a project with .history/ it stays
-- NULL until `migrate` imports the history and marks it. `migrate` sets it
-- to the current app version when the import succeeds.
ALTER TABLE projects ADD COLUMN IF NOT EXISTS harness varchar;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS workflow_version varchar;
-- The v7.0.1 migration records the app version (0001 seeded it as
-- 7.0.0a0); the version is set by the migration that ships it, never by
-- the seeds.
UPDATE app_meta SET meta_value = '7.0.1' WHERE meta_key = 'app_version';
