-- 0011_app_version — record the app version (v7.0.2).
--
-- The version is set by the migration that ships it, never by the seeds
-- (see 0010). v7.0.2 changes only the selftest scratch-DB creation (no
-- privilege escalation: the DSN user creates/drops the scratch DBs, so
-- it needs CREATEDB); no schema change.
UPDATE app_meta SET meta_value = '7.0.2' WHERE meta_key = 'app_version';
