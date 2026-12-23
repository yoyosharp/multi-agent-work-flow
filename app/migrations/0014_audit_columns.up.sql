-- 0014_audit_columns — audit columns on every table + tasks.last_action_at
-- (v7.0.4, design §5.8 ON_STALE + §5.9 audit columns).
--
-- Mutating tables carry created_at / created_by / updated_at / updated_by;
-- append-only tables (worklog, audit_trail, metrics, init_receipts, and the
-- build table import_receipts) carry created_at / created_by only. The build
-- table scenarios (not in the DBML) gets the mutating set. schema_migrations
-- is migration infrastructure and is excluded.
-- Times are epoch bigint; *_by is the actor (agent id / human / system).
-- Backfill: updated_at = created_at, *_by = 'system' (existing/imported rows).
-- config.changed_at is superseded by updated_at (renamed, values kept).
-- tasks.last_action_at is the ON_STALE idle clock: set only by real action,
-- never by park/resume writes; backfilled from updated_at / created_at.
-- Also: the ON_STALE park/resume transition edges, the stale_after_days
-- config default, and the plane template's ON_STALE boot line — so an
-- existing DB upgraded by migration alone (daemon boot, no seeds) is whole.
-- No SQL time function: backfilled times come from the rows themselves.

ALTER TABLE projects ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE project_locations ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE project_locations ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE project_locations ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE agent_roles ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE agent_roles ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE agent_roles ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE forms ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE forms ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE forms ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE transitions ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE transitions ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE transitions ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE notices ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE notices ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE notices ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE inbox ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE inbox ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE inbox ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE qa ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE qa ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE qa ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE artifacts ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE artifacts ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE artifacts ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE defect_ledger ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE defect_ledger ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE defect_ledger ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE routing_table ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE routing_table ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE routing_table ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS updated_by varchar;

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS updated_by varchar;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS last_action_at bigint;

ALTER TABLE agents ADD COLUMN IF NOT EXISTS created_at bigint;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS updated_by varchar;

ALTER TABLE guard_policy ADD COLUMN IF NOT EXISTS created_at bigint;
ALTER TABLE guard_policy ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE guard_policy ADD COLUMN IF NOT EXISTS updated_at bigint;
ALTER TABLE guard_policy ADD COLUMN IF NOT EXISTS updated_by varchar;

-- app_meta.updated_at predates the epoch convention (timestamp, 0001):
-- convert it to epoch bigint like every other audit time (§5.9).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'app_meta' AND column_name = 'updated_at'
                 AND data_type <> 'bigint') THEN
        ALTER TABLE app_meta ALTER COLUMN updated_at DROP DEFAULT;
        ALTER TABLE app_meta ALTER COLUMN updated_at TYPE bigint
            USING EXTRACT(EPOCH FROM updated_at)::bigint;
    END IF;
END $$;
ALTER TABLE app_meta ADD COLUMN IF NOT EXISTS created_at bigint;
ALTER TABLE app_meta ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE app_meta ADD COLUMN IF NOT EXISTS updated_by varchar;

-- config.changed_at is superseded by updated_at (design §5.9): rename keeps
-- the recorded change times as the audit updated_at.
ALTER TABLE config RENAME COLUMN changed_at TO updated_at;
ALTER TABLE config ADD COLUMN IF NOT EXISTS created_at bigint;
ALTER TABLE config ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE config ADD COLUMN IF NOT EXISTS updated_by varchar;

ALTER TABLE worklog ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE audit_trail ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE metrics ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE init_receipts ADD COLUMN IF NOT EXISTS created_by varchar;
ALTER TABLE import_receipts ADD COLUMN IF NOT EXISTS created_by varchar;

-- Backfill (existing and imported rows): *_by = 'system',
-- updated_at = created_at where it was never recorded.

UPDATE projects SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE nodes SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE project_locations SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE agent_roles SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE forms SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE transitions SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE claims SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE notices SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE inbox SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE qa SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE reviews SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE artifacts SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE decisions SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE defect_ledger SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE routing_table SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE scenarios SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');
UPDATE tasks SET created_by = COALESCE(created_by, 'system'), updated_at = COALESCE(updated_at, created_at), updated_by = COALESCE(updated_by, 'system');

UPDATE agents SET created_at = COALESCE(created_at, registered_at),
    created_by = COALESCE(created_by, 'system'),
    updated_at = COALESCE(updated_at, last_heartbeat, registered_at),
    updated_by = COALESCE(updated_by, 'system');
UPDATE guard_policy SET created_at = COALESCE(created_at, changed_at),
    created_by = COALESCE(created_by, changed_by, 'system'),
    updated_at = COALESCE(updated_at, changed_at),
    updated_by = COALESCE(updated_by, changed_by, 'system');
UPDATE app_meta SET created_at = COALESCE(created_at, updated_at),
    created_by = COALESCE(created_by, 'system'),
    updated_by = COALESCE(updated_by, 'system');
UPDATE config SET created_at = COALESCE(created_at, updated_at),
    created_by = COALESCE(created_by, 'system'),
    updated_by = COALESCE(updated_by, 'system');
UPDATE tasks SET last_action_at = COALESCE(last_action_at, updated_at, created_at);

UPDATE worklog SET created_by = COALESCE(created_by, 'system');
UPDATE audit_trail SET created_by = COALESCE(created_by, 'system');
UPDATE metrics SET created_by = COALESCE(created_by, 'system');
UPDATE init_receipts SET created_by = COALESCE(created_by, 'system');
UPDATE import_receipts SET created_by = COALESCE(created_by, 'system');

-- ON_STALE park/resume transition edges (design §5.8): park from any
-- non-final status (idle-timeout or human order), resume to the
-- phase-derived status on human touch. DELIVERED/CANCEL have no park edge.
INSERT INTO transitions (form_id, form_version, from_status, to_status, gate,
                         created_at, created_by, updated_at, updated_by)
SELECT NULL, NULL, v.from_status, v.to_status, v.gate,
       (SELECT MAX(created_at) FROM transitions), 'system',
       (SELECT MAX(created_at) FROM transitions), 'system'
FROM (VALUES
    ('PLANNED', 'ON_STALE', 'park'),
    ('IN_PROGRESS', 'ON_STALE', 'park'),
    ('IN_REVIEW', 'ON_STALE', 'park'),
    ('DONE', 'ON_STALE', 'park'),
    ('ON_STALE', 'PLANNED', 'human-touch'),
    ('ON_STALE', 'IN_PROGRESS', 'human-touch'),
    ('ON_STALE', 'IN_REVIEW', 'human-touch'),
    ('ON_STALE', 'DONE', 'human-touch')
) AS v(from_status, to_status, gate)
ON CONFLICT DO NOTHING;

-- stale_after_days config default (design §5.8): global 3, project override.
INSERT INTO config (config_key, scope, project_id, config_value,
                    created_at, created_by, updated_at, updated_by)
SELECT 'stale_after_days', 'global', NULL, '3',
       (SELECT MAX(updated_at) FROM config), 'system',
       (SELECT MAX(updated_at) FROM config), 'system'
WHERE NOT EXISTS (
    SELECT 1 FROM config
    WHERE scope = 'global' AND project_id IS NULL AND config_key = 'stale_after_days'
);

-- Plane template: the ON_STALE boot line (design §5.8). Templates change via
-- migration; the seed carries the same text for fresh installs.
UPDATE agent_roles
SET template = template || E'\n\nON_STALE tasks are parked: on boot, do not verify their detail — report them from the task list only (status, idle time, pending gate if any) until the human touches them again.',
    workflow_version = '7.0.4',
    updated_by = 'system'
WHERE name = 'plane' AND template NOT LIKE '%ON_STALE%';
