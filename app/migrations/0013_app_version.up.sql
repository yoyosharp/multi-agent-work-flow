-- 0013_app_version — record the app version (v7.0.3).
--
-- The version is set by the migration that ships it, never by the seeds
-- (see 0010). v7.0.3 folds the topology work (0012) into the v7.0.2
-- work-tree state; there is no separate push for v7.0.2.
UPDATE app_meta SET meta_value = '7.0.3' WHERE meta_key = 'app_version';
