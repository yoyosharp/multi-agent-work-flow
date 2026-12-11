-- 0012_topology down: restore the pre-topology schema.
--
-- Reverses the up file: drops the new tables and FKs, renames
-- workflow_version back to version, restores the jsonb and timestamp
-- columns (with their old defaults). No live data exists, so the
-- drop-and-re-add conversions lose nothing that matters.

DROP TABLE IF EXISTS project_locations;

-- Drop the node FKs before the nodes table (they depend on it).
ALTER TABLE agents DROP CONSTRAINT IF EXISTS agents_node_id_fk;
ALTER TABLE agents DROP CONSTRAINT IF EXISTS agents_role_fk;
ALTER TABLE agents DROP COLUMN IF EXISTS project_id;
ALTER TABLE init_receipts DROP CONSTRAINT IF EXISTS init_receipts_node_id_fk;
ALTER TABLE defect_ledger DROP CONSTRAINT IF EXISTS defect_ledger_node_id_fk;

DROP TABLE IF EXISTS nodes;

ALTER TABLE projects ADD COLUMN repo varchar;
ALTER TABLE projects ADD COLUMN harness varchar;

ALTER TABLE init_receipts DROP COLUMN IF EXISTS receipt_type;
ALTER TABLE init_receipts RENAME COLUMN workflow_version TO version;

ALTER TABLE defect_ledger RENAME COLUMN workflow_version TO version;
ALTER TABLE agent_roles RENAME COLUMN workflow_version TO version;
ALTER TABLE routing_table RENAME COLUMN workflow_version TO version;

ALTER TABLE app_meta DROP COLUMN IF EXISTS updated_at;
ALTER TABLE app_meta ADD COLUMN updated_at timestamp NOT NULL DEFAULT now();

-- JSON back to jsonb.
ALTER TABLE forms ALTER COLUMN phases DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN phases TYPE jsonb USING phases::jsonb;
ALTER TABLE forms ALTER COLUMN phases SET DEFAULT '[]'::jsonb;
ALTER TABLE forms ALTER COLUMN gates DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN gates TYPE jsonb USING gates::jsonb;
ALTER TABLE forms ALTER COLUMN gates SET DEFAULT '[]'::jsonb;
ALTER TABLE forms ALTER COLUMN artifacts DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN artifacts TYPE jsonb USING artifacts::jsonb;
ALTER TABLE forms ALTER COLUMN artifacts SET DEFAULT '[]'::jsonb;
ALTER TABLE forms ALTER COLUMN charter_requirements DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN charter_requirements TYPE jsonb USING charter_requirements::jsonb;
ALTER TABLE forms ALTER COLUMN charter_requirements SET DEFAULT '[]'::jsonb;
ALTER TABLE forms ALTER COLUMN done_criteria DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN done_criteria TYPE jsonb USING done_criteria::jsonb;
ALTER TABLE forms ALTER COLUMN done_criteria SET DEFAULT '{}'::jsonb;
ALTER TABLE forms ALTER COLUMN carve_outs DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN carve_outs TYPE jsonb USING carve_outs::jsonb;
ALTER TABLE forms ALTER COLUMN carve_outs SET DEFAULT '[]'::jsonb;

ALTER TABLE claims ALTER COLUMN resource_tokens DROP DEFAULT;
ALTER TABLE claims ALTER COLUMN resource_tokens TYPE jsonb USING resource_tokens::jsonb;
ALTER TABLE claims ALTER COLUMN resource_tokens SET DEFAULT '[]'::jsonb;

ALTER TABLE notices ALTER COLUMN body DROP DEFAULT;
ALTER TABLE notices ALTER COLUMN body TYPE jsonb USING body::jsonb;
ALTER TABLE notices ALTER COLUMN body SET DEFAULT '{}'::jsonb;

ALTER TABLE inbox ALTER COLUMN body DROP DEFAULT;
ALTER TABLE inbox ALTER COLUMN body TYPE jsonb USING body::jsonb;
ALTER TABLE inbox ALTER COLUMN body SET DEFAULT '{}'::jsonb;

ALTER TABLE reviews ALTER COLUMN findings DROP DEFAULT;
ALTER TABLE reviews ALTER COLUMN findings TYPE jsonb USING findings::jsonb;
ALTER TABLE reviews ALTER COLUMN findings SET DEFAULT '[]'::jsonb;

ALTER TABLE init_receipts ALTER COLUMN adaptations DROP DEFAULT;
ALTER TABLE init_receipts ALTER COLUMN adaptations TYPE jsonb USING adaptations::jsonb;
ALTER TABLE init_receipts ALTER COLUMN adaptations SET DEFAULT '{}'::jsonb;
ALTER TABLE init_receipts ALTER COLUMN verification DROP DEFAULT;
ALTER TABLE init_receipts ALTER COLUMN verification TYPE jsonb USING verification::jsonb;
ALTER TABLE init_receipts ALTER COLUMN verification SET DEFAULT '{}'::jsonb;

ALTER TABLE guard_policy ALTER COLUMN rule DROP DEFAULT;
ALTER TABLE guard_policy ALTER COLUMN rule TYPE jsonb USING rule::jsonb;
ALTER TABLE guard_policy ALTER COLUMN rule SET DEFAULT '{}'::jsonb;

ALTER TABLE config ALTER COLUMN config_value DROP DEFAULT;
ALTER TABLE config ALTER COLUMN config_value TYPE jsonb USING config_value::jsonb;
ALTER TABLE config ALTER COLUMN config_value SET DEFAULT '{}'::jsonb;

ALTER TABLE scenarios ALTER COLUMN moves TYPE jsonb USING moves::jsonb;

ALTER TABLE import_receipts ALTER COLUMN counts DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN counts TYPE jsonb USING counts::jsonb;
ALTER TABLE import_receipts ALTER COLUMN counts SET DEFAULT '{}'::jsonb;
ALTER TABLE import_receipts ALTER COLUMN skipped DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN skipped TYPE jsonb USING skipped::jsonb;
ALTER TABLE import_receipts ALTER COLUMN skipped SET DEFAULT '[]'::jsonb;
ALTER TABLE import_receipts ALTER COLUMN missing DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN missing TYPE jsonb USING missing::jsonb;
ALTER TABLE import_receipts ALTER COLUMN missing SET DEFAULT '[]'::jsonb;
ALTER TABLE import_receipts ALTER COLUMN unmatched_files DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN unmatched_files TYPE jsonb USING unmatched_files::jsonb;
ALTER TABLE import_receipts ALTER COLUMN unmatched_files SET DEFAULT '[]'::jsonb;

-- Timestamps back.
ALTER TABLE projects DROP COLUMN IF EXISTS created_at;
ALTER TABLE projects ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE agent_roles DROP COLUMN IF EXISTS created_at;
ALTER TABLE agent_roles ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE forms DROP COLUMN IF EXISTS created_at;
ALTER TABLE forms ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE transitions DROP COLUMN IF EXISTS created_at;
ALTER TABLE transitions ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE tasks DROP COLUMN IF EXISTS created_at;
ALTER TABLE tasks ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE tasks DROP COLUMN IF EXISTS updated_at;
ALTER TABLE tasks ADD COLUMN updated_at timestamp NOT NULL DEFAULT now();
ALTER TABLE claims DROP COLUMN IF EXISTS created_at;
ALTER TABLE claims ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE notices DROP COLUMN IF EXISTS created_at;
ALTER TABLE notices ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE inbox DROP COLUMN IF EXISTS created_at;
ALTER TABLE inbox ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE qa DROP COLUMN IF EXISTS created_at;
ALTER TABLE qa ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE reviews DROP COLUMN IF EXISTS created_at;
ALTER TABLE reviews ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE worklog DROP COLUMN IF EXISTS created_at;
ALTER TABLE worklog ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE artifacts DROP COLUMN IF EXISTS created_at;
ALTER TABLE artifacts ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE agents DROP COLUMN IF EXISTS last_heartbeat CASCADE;
ALTER TABLE agents ADD COLUMN last_heartbeat timestamp;
ALTER TABLE agents DROP COLUMN IF EXISTS registered_at;
ALTER TABLE agents ADD COLUMN registered_at timestamp NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS agents_role_idx ON agents (role, last_heartbeat);
ALTER TABLE locks DROP COLUMN IF EXISTS expires_at;
ALTER TABLE locks ADD COLUMN expires_at timestamp;
ALTER TABLE locks DROP COLUMN IF EXISTS created_at;
ALTER TABLE locks ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE decisions DROP COLUMN IF EXISTS expires_at;
ALTER TABLE decisions ADD COLUMN expires_at timestamp;
ALTER TABLE decisions DROP COLUMN IF EXISTS created_at;
ALTER TABLE decisions ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE init_receipts DROP COLUMN IF EXISTS created_at;
ALTER TABLE init_receipts ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE defect_ledger DROP COLUMN IF EXISTS created_at;
ALTER TABLE defect_ledger ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE guard_policy DROP COLUMN IF EXISTS changed_at;
ALTER TABLE guard_policy ADD COLUMN changed_at timestamp NOT NULL DEFAULT now();
ALTER TABLE routing_table DROP COLUMN IF EXISTS created_at;
ALTER TABLE routing_table ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE config DROP COLUMN IF EXISTS changed_at;
ALTER TABLE config ADD COLUMN changed_at timestamp NOT NULL DEFAULT now();
ALTER TABLE metrics DROP COLUMN IF EXISTS created_at;
ALTER TABLE metrics ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE audit_trail DROP COLUMN IF EXISTS created_at;
ALTER TABLE audit_trail ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE scenarios DROP COLUMN IF EXISTS created_at;
ALTER TABLE scenarios ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
ALTER TABLE import_receipts DROP COLUMN IF EXISTS created_at;
ALTER TABLE import_receipts ADD COLUMN created_at timestamp NOT NULL DEFAULT now();
