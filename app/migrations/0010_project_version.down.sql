ALTER TABLE projects DROP COLUMN IF EXISTS workflow_version;
ALTER TABLE projects DROP COLUMN IF EXISTS harness;
UPDATE app_meta SET meta_value = '7.0.0a0' WHERE meta_key = 'app_version';
