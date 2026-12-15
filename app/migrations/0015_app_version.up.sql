-- 0015_app_version — record the app version (v7.0.4).
--
-- The version is set by the migration that ships it, never by the seeds
-- (see 0010). v7.0.4 adds ON_STALE parked tasks, the board additions
-- (projects list/metrics, harness/MCP status, task detail slots), and
-- audit columns on every table (0014).
UPDATE app_meta SET meta_value = '7.0.4', updated_by = 'system'
WHERE meta_key = 'app_version';
