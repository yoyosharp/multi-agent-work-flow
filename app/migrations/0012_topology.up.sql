-- 0012_topology — the multi-node, multi-plane topology model (v7.0.3).
--
-- Design §2.5 / DBML, decided 2026-12-10, approved 2026-12-11. There is
-- NO live data (no real adoption yet), so no backward-compatible data
-- migration: columns are dropped and re-added where a conversion would
-- need a Postgres-specific function, and the new tables are created
-- directly in their final shape.
--
-- What changes:
-- - New tables: nodes (node_id PK; install creates the row) and
--   project_locations (PK (project_id, node_id) — the repo location for
--   a project ON ONE NODE). agents gains project_id (the plane's claimed
--   project / the worker's task's project).
-- - projects loses repo and harness (they move to project_locations).
-- - Every node_id becomes a FK to nodes.node_id (project_locations,
--   agents, init_receipts, defect_ledger). agents.role becomes a FK to
--   agent_roles.name.
-- - Bare `version` columns are renamed to workflow_version
--   (agent_roles, init_receipts, defect_ledger, routing_table).
-- - init_receipts gains receipt_type ('install' or 'update').
-- - nodes gains the master/version columns (is_master, master_version,
--   app_version) — schema only; the master claim mechanism is
--   packaging-draft behavior and is NOT part of this build.
-- - JSON as TEXT (design §3.1): the 19 jsonb columns become TEXT (a JSON
--   string). The conversion is `USING <col>::text` — a plain cast, no
--   Postgres JSON operator. Defaults are dropped first and re-set as
--   plain text literals.
-- - Datetime as epoch (design §3.1): the timestamp columns become
--   BIGINT epoch seconds (UTC). The conversion drops and re-adds the
--   column (no EXTRACT, no now() in this file) — there is no live data
--   to convert. Columns come back as plain bigint, no default: the app
--   passes the current epoch as a parameter on every insert.
--
-- No Postgres-specific JSON SQL (::jsonb, ||, ->>) and no Postgres time
-- SQL (now(), ::interval, EXTRACT(EPOCH ...)) in this file.

-- ── New tables ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS nodes (
    node_id varchar PRIMARY KEY,
    created_at bigint,
    is_master boolean,
    master_version varchar,
    app_version varchar
);

CREATE TABLE IF NOT EXISTS project_locations (
    project_id varchar NOT NULL REFERENCES projects (project_id),
    node_id varchar NOT NULL REFERENCES nodes (node_id),
    repo varchar,
    harness varchar,
    created_at bigint,
    PRIMARY KEY (project_id, node_id)
);

-- ── projects: repo and harness move to project_locations ───────────────

ALTER TABLE projects DROP COLUMN IF EXISTS repo;
ALTER TABLE projects DROP COLUMN IF EXISTS harness;

-- ── agents: project_id + FKs ────────────────────────────────────────────

ALTER TABLE agents ADD COLUMN IF NOT EXISTS project_id varchar REFERENCES projects (project_id);
ALTER TABLE agents ADD CONSTRAINT agents_node_id_fk
    FOREIGN KEY (node_id) REFERENCES nodes (node_id);
ALTER TABLE agents ADD CONSTRAINT agents_role_fk
    FOREIGN KEY (role) REFERENCES agent_roles (name);

-- ── init_receipts: receipt_type + workflow_version + node FK ────────────

ALTER TABLE init_receipts ADD COLUMN IF NOT EXISTS receipt_type varchar;
ALTER TABLE init_receipts RENAME COLUMN version TO workflow_version;
ALTER TABLE init_receipts ADD CONSTRAINT init_receipts_node_id_fk
    FOREIGN KEY (node_id) REFERENCES nodes (node_id);

-- ── defect_ledger / agent_roles / routing_table: version -> workflow_version

ALTER TABLE defect_ledger RENAME COLUMN version TO workflow_version;
ALTER TABLE defect_ledger ADD CONSTRAINT defect_ledger_node_id_fk
    FOREIGN KEY (node_id) REFERENCES nodes (node_id);
ALTER TABLE agent_roles RENAME COLUMN version TO workflow_version;
ALTER TABLE routing_table RENAME COLUMN version TO workflow_version;

-- ── app_meta: updated_at becomes epoch ──────────────────────────────────

ALTER TABLE app_meta DROP COLUMN IF EXISTS updated_at;
ALTER TABLE app_meta ADD COLUMN updated_at bigint;

-- ── JSON as TEXT (19 columns) ───────────────────────────────────────────
-- Pattern per column: drop the jsonb default, change the type with a
-- plain cast, set the default as a plain text literal.

ALTER TABLE forms ALTER COLUMN phases DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN phases TYPE text USING phases::text;
ALTER TABLE forms ALTER COLUMN phases SET DEFAULT '[]';
ALTER TABLE forms ALTER COLUMN gates DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN gates TYPE text USING gates::text;
ALTER TABLE forms ALTER COLUMN gates SET DEFAULT '[]';
ALTER TABLE forms ALTER COLUMN artifacts DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN artifacts TYPE text USING artifacts::text;
ALTER TABLE forms ALTER COLUMN artifacts SET DEFAULT '[]';
ALTER TABLE forms ALTER COLUMN charter_requirements DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN charter_requirements TYPE text USING charter_requirements::text;
ALTER TABLE forms ALTER COLUMN charter_requirements SET DEFAULT '[]';
ALTER TABLE forms ALTER COLUMN done_criteria DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN done_criteria TYPE text USING done_criteria::text;
ALTER TABLE forms ALTER COLUMN done_criteria SET DEFAULT '{}';
ALTER TABLE forms ALTER COLUMN carve_outs DROP DEFAULT;
ALTER TABLE forms ALTER COLUMN carve_outs TYPE text USING carve_outs::text;
ALTER TABLE forms ALTER COLUMN carve_outs SET DEFAULT '[]';

ALTER TABLE claims ALTER COLUMN resource_tokens DROP DEFAULT;
ALTER TABLE claims ALTER COLUMN resource_tokens TYPE text USING resource_tokens::text;
ALTER TABLE claims ALTER COLUMN resource_tokens SET DEFAULT '[]';

ALTER TABLE notices ALTER COLUMN body DROP DEFAULT;
ALTER TABLE notices ALTER COLUMN body TYPE text USING body::text;
ALTER TABLE notices ALTER COLUMN body SET DEFAULT '{}';

ALTER TABLE inbox ALTER COLUMN body DROP DEFAULT;
ALTER TABLE inbox ALTER COLUMN body TYPE text USING body::text;
ALTER TABLE inbox ALTER COLUMN body SET DEFAULT '{}';

ALTER TABLE reviews ALTER COLUMN findings DROP DEFAULT;
ALTER TABLE reviews ALTER COLUMN findings TYPE text USING findings::text;
ALTER TABLE reviews ALTER COLUMN findings SET DEFAULT '[]';

ALTER TABLE init_receipts ALTER COLUMN adaptations DROP DEFAULT;
ALTER TABLE init_receipts ALTER COLUMN adaptations TYPE text USING adaptations::text;
ALTER TABLE init_receipts ALTER COLUMN adaptations SET DEFAULT '{}';
ALTER TABLE init_receipts ALTER COLUMN verification DROP DEFAULT;
ALTER TABLE init_receipts ALTER COLUMN verification TYPE text USING verification::text;
ALTER TABLE init_receipts ALTER COLUMN verification SET DEFAULT '{}';

ALTER TABLE guard_policy ALTER COLUMN rule DROP DEFAULT;
ALTER TABLE guard_policy ALTER COLUMN rule TYPE text USING rule::text;
ALTER TABLE guard_policy ALTER COLUMN rule SET DEFAULT '{}';

ALTER TABLE config ALTER COLUMN config_value DROP DEFAULT;
ALTER TABLE config ALTER COLUMN config_value TYPE text USING config_value::text;
ALTER TABLE config ALTER COLUMN config_value SET DEFAULT '{}';

ALTER TABLE scenarios ALTER COLUMN moves TYPE text USING moves::text;

ALTER TABLE import_receipts ALTER COLUMN counts DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN counts TYPE text USING counts::text;
ALTER TABLE import_receipts ALTER COLUMN counts SET DEFAULT '{}';
ALTER TABLE import_receipts ALTER COLUMN skipped DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN skipped TYPE text USING skipped::text;
ALTER TABLE import_receipts ALTER COLUMN skipped SET DEFAULT '[]';
ALTER TABLE import_receipts ALTER COLUMN missing DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN missing TYPE text USING missing::text;
ALTER TABLE import_receipts ALTER COLUMN missing SET DEFAULT '[]';
ALTER TABLE import_receipts ALTER COLUMN unmatched_files DROP DEFAULT;
ALTER TABLE import_receipts ALTER COLUMN unmatched_files TYPE text USING unmatched_files::text;
ALTER TABLE import_receipts ALTER COLUMN unmatched_files SET DEFAULT '[]';

-- ── Datetime as epoch (timestamp -> bigint, drop + re-add) ──────────────
-- No live data to convert: the column is dropped and re-added as a
-- plain bigint with no default. The app passes the current epoch as a
-- parameter on every insert (design §3.1).

ALTER TABLE projects DROP COLUMN IF EXISTS created_at;
ALTER TABLE projects ADD COLUMN created_at bigint;
ALTER TABLE agent_roles DROP COLUMN IF EXISTS created_at;
ALTER TABLE agent_roles ADD COLUMN created_at bigint;
ALTER TABLE forms DROP COLUMN IF EXISTS created_at;
ALTER TABLE forms ADD COLUMN created_at bigint;
ALTER TABLE transitions DROP COLUMN IF EXISTS created_at;
ALTER TABLE transitions ADD COLUMN created_at bigint;
ALTER TABLE tasks DROP COLUMN IF EXISTS created_at;
ALTER TABLE tasks ADD COLUMN created_at bigint;
ALTER TABLE tasks DROP COLUMN IF EXISTS updated_at;
ALTER TABLE tasks ADD COLUMN updated_at bigint;
ALTER TABLE claims DROP COLUMN IF EXISTS created_at;
ALTER TABLE claims ADD COLUMN created_at bigint;
ALTER TABLE notices DROP COLUMN IF EXISTS created_at;
ALTER TABLE notices ADD COLUMN created_at bigint;
ALTER TABLE inbox DROP COLUMN IF EXISTS created_at;
ALTER TABLE inbox ADD COLUMN created_at bigint;
ALTER TABLE qa DROP COLUMN IF EXISTS created_at;
ALTER TABLE qa ADD COLUMN created_at bigint;
ALTER TABLE reviews DROP COLUMN IF EXISTS created_at;
ALTER TABLE reviews ADD COLUMN created_at bigint;
ALTER TABLE worklog DROP COLUMN IF EXISTS created_at;
ALTER TABLE worklog ADD COLUMN created_at bigint;
ALTER TABLE artifacts DROP COLUMN IF EXISTS created_at;
ALTER TABLE artifacts ADD COLUMN created_at bigint;
-- agents.last_heartbeat is in the agents_role_idx index: drop the column
-- CASCADE (which drops the index) and recreate the index afterwards.
ALTER TABLE agents DROP COLUMN IF EXISTS last_heartbeat CASCADE;
ALTER TABLE agents ADD COLUMN last_heartbeat bigint;
ALTER TABLE agents DROP COLUMN IF EXISTS registered_at;
ALTER TABLE agents ADD COLUMN registered_at bigint;
CREATE INDEX IF NOT EXISTS agents_role_idx ON agents (role, last_heartbeat);
ALTER TABLE locks DROP COLUMN IF EXISTS expires_at;
ALTER TABLE locks ADD COLUMN expires_at bigint;
ALTER TABLE locks DROP COLUMN IF EXISTS created_at;
ALTER TABLE locks ADD COLUMN created_at bigint;
ALTER TABLE decisions DROP COLUMN IF EXISTS expires_at;
ALTER TABLE decisions ADD COLUMN expires_at bigint;
ALTER TABLE decisions DROP COLUMN IF EXISTS created_at;
ALTER TABLE decisions ADD COLUMN created_at bigint;
ALTER TABLE init_receipts DROP COLUMN IF EXISTS created_at;
ALTER TABLE init_receipts ADD COLUMN created_at bigint;
ALTER TABLE defect_ledger DROP COLUMN IF EXISTS created_at;
ALTER TABLE defect_ledger ADD COLUMN created_at bigint;
ALTER TABLE guard_policy DROP COLUMN IF EXISTS changed_at;
ALTER TABLE guard_policy ADD COLUMN changed_at bigint;
ALTER TABLE routing_table DROP COLUMN IF EXISTS created_at;
ALTER TABLE routing_table ADD COLUMN created_at bigint;
ALTER TABLE config DROP COLUMN IF EXISTS changed_at;
ALTER TABLE config ADD COLUMN changed_at bigint;
ALTER TABLE metrics DROP COLUMN IF EXISTS created_at;
ALTER TABLE metrics ADD COLUMN created_at bigint;
ALTER TABLE audit_trail DROP COLUMN IF EXISTS created_at;
ALTER TABLE audit_trail ADD COLUMN created_at bigint;
ALTER TABLE scenarios DROP COLUMN IF EXISTS created_at;
ALTER TABLE scenarios ADD COLUMN created_at bigint;
ALTER TABLE import_receipts DROP COLUMN IF EXISTS created_at;
ALTER TABLE import_receipts ADD COLUMN created_at bigint;
