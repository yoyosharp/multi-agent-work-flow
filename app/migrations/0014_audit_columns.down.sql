-- 0014_audit_columns down: drop the audit columns + last_action_at, the
-- ON_STALE edges/config/template line, and restore config.changed_at.
-- Audit values are lost on rollback (the columns are the record).


DELETE FROM transitions
WHERE form_id IS NULL
  AND ((to_status = 'ON_STALE' AND gate = 'park')
       OR (from_status = 'ON_STALE' AND gate = 'human-touch'));
DELETE FROM config
WHERE scope = 'global' AND project_id IS NULL AND config_key = 'stale_after_days';
UPDATE agent_roles
SET template = replace(template, E'\n\nON_STALE tasks are parked: on boot, do not verify their detail — report them from the task list only (status, idle time, pending gate if any) until the human touches them again.', ''),
    workflow_version = '7.0.1'
WHERE name = 'plane';

ALTER TABLE projects DROP COLUMN IF EXISTS created_by;
ALTER TABLE projects DROP COLUMN IF EXISTS updated_at;
ALTER TABLE projects DROP COLUMN IF EXISTS updated_by;
ALTER TABLE nodes DROP COLUMN IF EXISTS created_by;
ALTER TABLE nodes DROP COLUMN IF EXISTS updated_at;
ALTER TABLE nodes DROP COLUMN IF EXISTS updated_by;
ALTER TABLE project_locations DROP COLUMN IF EXISTS created_by;
ALTER TABLE project_locations DROP COLUMN IF EXISTS updated_at;
ALTER TABLE project_locations DROP COLUMN IF EXISTS updated_by;
ALTER TABLE agent_roles DROP COLUMN IF EXISTS created_by;
ALTER TABLE agent_roles DROP COLUMN IF EXISTS updated_at;
ALTER TABLE agent_roles DROP COLUMN IF EXISTS updated_by;
ALTER TABLE forms DROP COLUMN IF EXISTS created_by;
ALTER TABLE forms DROP COLUMN IF EXISTS updated_at;
ALTER TABLE forms DROP COLUMN IF EXISTS updated_by;
ALTER TABLE transitions DROP COLUMN IF EXISTS created_by;
ALTER TABLE transitions DROP COLUMN IF EXISTS updated_at;
ALTER TABLE transitions DROP COLUMN IF EXISTS updated_by;
ALTER TABLE claims DROP COLUMN IF EXISTS created_by;
ALTER TABLE claims DROP COLUMN IF EXISTS updated_at;
ALTER TABLE claims DROP COLUMN IF EXISTS updated_by;
ALTER TABLE notices DROP COLUMN IF EXISTS created_by;
ALTER TABLE notices DROP COLUMN IF EXISTS updated_at;
ALTER TABLE notices DROP COLUMN IF EXISTS updated_by;
ALTER TABLE inbox DROP COLUMN IF EXISTS created_by;
ALTER TABLE inbox DROP COLUMN IF EXISTS updated_at;
ALTER TABLE inbox DROP COLUMN IF EXISTS updated_by;
ALTER TABLE qa DROP COLUMN IF EXISTS created_by;
ALTER TABLE qa DROP COLUMN IF EXISTS updated_at;
ALTER TABLE qa DROP COLUMN IF EXISTS updated_by;
ALTER TABLE reviews DROP COLUMN IF EXISTS created_by;
ALTER TABLE reviews DROP COLUMN IF EXISTS updated_at;
ALTER TABLE reviews DROP COLUMN IF EXISTS updated_by;
ALTER TABLE artifacts DROP COLUMN IF EXISTS created_by;
ALTER TABLE artifacts DROP COLUMN IF EXISTS updated_at;
ALTER TABLE artifacts DROP COLUMN IF EXISTS updated_by;
ALTER TABLE decisions DROP COLUMN IF EXISTS created_by;
ALTER TABLE decisions DROP COLUMN IF EXISTS updated_at;
ALTER TABLE decisions DROP COLUMN IF EXISTS updated_by;
ALTER TABLE defect_ledger DROP COLUMN IF EXISTS created_by;
ALTER TABLE defect_ledger DROP COLUMN IF EXISTS updated_at;
ALTER TABLE defect_ledger DROP COLUMN IF EXISTS updated_by;
ALTER TABLE routing_table DROP COLUMN IF EXISTS created_by;
ALTER TABLE routing_table DROP COLUMN IF EXISTS updated_at;
ALTER TABLE routing_table DROP COLUMN IF EXISTS updated_by;
ALTER TABLE scenarios DROP COLUMN IF EXISTS created_by;
ALTER TABLE scenarios DROP COLUMN IF EXISTS updated_at;
ALTER TABLE scenarios DROP COLUMN IF EXISTS updated_by;

ALTER TABLE tasks DROP COLUMN IF EXISTS created_by;
ALTER TABLE tasks DROP COLUMN IF EXISTS updated_by;
ALTER TABLE tasks DROP COLUMN IF EXISTS last_action_at;
ALTER TABLE agents DROP COLUMN IF EXISTS created_at;
ALTER TABLE agents DROP COLUMN IF EXISTS created_by;
ALTER TABLE agents DROP COLUMN IF EXISTS updated_at;
ALTER TABLE agents DROP COLUMN IF EXISTS updated_by;
ALTER TABLE guard_policy DROP COLUMN IF EXISTS created_at;
ALTER TABLE guard_policy DROP COLUMN IF EXISTS created_by;
ALTER TABLE guard_policy DROP COLUMN IF EXISTS updated_at;
ALTER TABLE guard_policy DROP COLUMN IF EXISTS updated_by;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'app_meta' AND column_name = 'updated_at'
                 AND data_type = 'bigint') THEN
        ALTER TABLE app_meta ALTER COLUMN updated_at TYPE timestamp
            USING to_timestamp(updated_at);
        ALTER TABLE app_meta ALTER COLUMN updated_at SET DEFAULT now();
    END IF;
END $$;
ALTER TABLE app_meta DROP COLUMN IF EXISTS created_at;
ALTER TABLE app_meta DROP COLUMN IF EXISTS created_by;
ALTER TABLE app_meta DROP COLUMN IF EXISTS updated_by;
ALTER TABLE config DROP COLUMN IF EXISTS created_at;
ALTER TABLE config DROP COLUMN IF EXISTS created_by;
ALTER TABLE config DROP COLUMN IF EXISTS updated_by;
ALTER TABLE config RENAME COLUMN updated_at TO changed_at;

ALTER TABLE worklog DROP COLUMN IF EXISTS created_by;
ALTER TABLE audit_trail DROP COLUMN IF EXISTS created_by;
ALTER TABLE metrics DROP COLUMN IF EXISTS created_by;
ALTER TABLE init_receipts DROP COLUMN IF EXISTS created_by;
ALTER TABLE import_receipts DROP COLUMN IF EXISTS created_by;