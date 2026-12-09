-- 0002_schema: the 22 tables from v7-dbml.dbml (design, not a build order).
--
-- Translation notes (DBML -> Postgres; semantics preserved, no design change):
-- 1. config: the DBML keys it (scope, project_id, config_key) with
--    project_id NULL = global. A Postgres PK cannot hold NULL, so config gets
--    a surrogate PK (config_id) plus a UNIQUE index on
--    (scope, COALESCE(project_id, ''), config_key). One row per scope+project+key.
-- 2. forms: the DBML keys it form_id, but rows are append-only per version (a
--    changed form writes a new row with the same form_id). The PK is
--    (form_id, form_version). form_version 0 = the seed row, no version yet;
--    versioning starts at 1 on the first change via migration.
-- 3. transitions/tasks reference forms by (form_id, form_version). A NULL in
--    either column means "no specific version" (NULL form_id = the global
--    pipeline order); Postgres skips the FK check when any key column is NULL.
-- 4. agents.node_id / defect_ledger.node_id reference init_receipts.node_id,
--    which is not unique (one receipt per init run). No DB-level FK; the app
--    enforces that a node is registered via init before agents register.
-- 5. Identity columns use GENERATED ALWAYS AS IDENTITY (not serial).

CREATE TABLE IF NOT EXISTS projects (
    project_id varchar PRIMARY KEY,
    name varchar,
    repo varchar,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS agent_roles (
    name varchar PRIMARY KEY,
    template text NOT NULL,
    version varchar NOT NULL,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS forms (
    form_id varchar NOT NULL,
    form_version int NOT NULL DEFAULT 0,
    schema_version int NOT NULL DEFAULT 1,
    phases jsonb NOT NULL DEFAULT '[]'::jsonb,
    gates jsonb NOT NULL DEFAULT '[]'::jsonb,
    artifacts jsonb NOT NULL DEFAULT '[]'::jsonb,
    charter_requirements jsonb NOT NULL DEFAULT '[]'::jsonb,
    done_criteria jsonb NOT NULL DEFAULT '{}'::jsonb,
    carve_outs jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamp NOT NULL DEFAULT now(),
    PRIMARY KEY (form_id, form_version)
);

CREATE TABLE IF NOT EXISTS transitions (
    transition_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    form_id varchar,
    form_version int,
    from_status varchar NOT NULL,
    to_status varchar NOT NULL,
    gate varchar,
    created_at timestamp NOT NULL DEFAULT now(),
    FOREIGN KEY (form_id, form_version) REFERENCES forms (form_id, form_version)
);
-- One row per (form, version, from, to): the seed applier relies on this to
-- stay idempotent (bare ON CONFLICT DO NOTHING). NULL form = the global order.
CREATE UNIQUE INDEX IF NOT EXISTS transitions_unique_idx
    ON transitions ((COALESCE(form_id, '')), (COALESCE(form_version, -1)), from_status, to_status);

CREATE TABLE IF NOT EXISTS tasks (
    task_id varchar PRIMARY KEY,
    project_id varchar NOT NULL REFERENCES projects (project_id),
    form_id varchar NOT NULL,
    form_version int NOT NULL DEFAULT 0,
    status varchar NOT NULL,
    phase varchar NOT NULL,
    goal text,
    created_at timestamp NOT NULL DEFAULT now(),
    updated_at timestamp NOT NULL DEFAULT now(),
    FOREIGN KEY (form_id, form_version) REFERENCES forms (form_id, form_version)
);
CREATE INDEX IF NOT EXISTS tasks_status_idx ON tasks (status);
CREATE INDEX IF NOT EXISTS tasks_project_idx ON tasks (project_id);

CREATE TABLE IF NOT EXISTS claims (
    claim_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar NOT NULL REFERENCES tasks (task_id),
    worker_id varchar,
    phase varchar,
    resource_tokens jsonb NOT NULL DEFAULT '[]'::jsonb,
    status varchar NOT NULL,
    reason text,
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS claims_task_idx ON claims (task_id, status);

CREATE TABLE IF NOT EXISTS notices (
    notice_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    recipient_role varchar,
    notice_type varchar,
    body jsonb NOT NULL DEFAULT '{}'::jsonb,
    is_pending boolean NOT NULL DEFAULT true,
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notices_pending_idx ON notices (recipient_role, is_pending);

CREATE TABLE IF NOT EXISTS inbox (
    inbox_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    sender varchar,
    recipient_role varchar,
    message_type varchar,
    body jsonb NOT NULL DEFAULT '{}'::jsonb,
    status varchar NOT NULL DEFAULT 'HELD',
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS inbox_recipient_idx ON inbox (recipient_role, status);

CREATE TABLE IF NOT EXISTS qa (
    qa_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    question text,
    answer text,
    status varchar NOT NULL DEFAULT 'OPEN',
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS qa_task_idx ON qa (task_id, status);

CREATE TABLE IF NOT EXISTS reviews (
    review_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    phase varchar,
    reviewer varchar,
    verdict varchar,
    findings jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS reviews_task_idx ON reviews (task_id);

CREATE TABLE IF NOT EXISTS worklog (
    worklog_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    agent_id varchar,
    entry text,
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS worklog_task_idx ON worklog (task_id);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    name varchar,
    phase varchar,
    kind varchar,
    required boolean NOT NULL DEFAULT false,
    content_ref varchar,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS agents (
    agent_id varchar PRIMARY KEY,
    pid int,
    harness varchar,
    role varchar,
    task_id varchar REFERENCES tasks (task_id),
    node_id varchar,
    last_heartbeat timestamp,
    registered_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agents_role_idx ON agents (role, last_heartbeat);

CREATE TABLE IF NOT EXISTS locks (
    lock_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    holder varchar,
    expires_at timestamp,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    gate varchar,
    verdict varchar,
    decided_by varchar,
    expires_at timestamp,
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS decisions_task_idx ON decisions (task_id, verdict);

CREATE TABLE IF NOT EXISTS init_receipts (
    receipt_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    node_id varchar NOT NULL,
    harness varchar,
    version varchar,
    platform varchar,
    adaptations jsonb NOT NULL DEFAULT '{}'::jsonb,
    verification jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS defect_ledger (
    defect_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    node_id varchar,
    harness varchar,
    version varchar,
    description text,
    location varchar,
    workaround text,
    fixed_in_version varchar,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS guard_policy (
    policy_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name varchar,
    rule jsonb NOT NULL DEFAULT '{}'::jsonb,
    changed_by varchar,
    changed_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS routing_table (
    route_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event varchar,
    recipient_role varchar,
    version varchar,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS config (
    config_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    config_key varchar NOT NULL,
    scope varchar NOT NULL,
    project_id varchar REFERENCES projects (project_id),
    config_value jsonb NOT NULL DEFAULT '{}'::jsonb,
    changed_at timestamp NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS config_scope_key_uidx
    ON config (scope, (COALESCE(project_id, '')), config_key);

CREATE TABLE IF NOT EXISTS metrics (
    metric_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar REFERENCES tasks (task_id),
    phase varchar,
    metric_name varchar,
    metric_value numeric,
    created_at timestamp NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_trail (
    audit_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity varchar,
    entity_id varchar,
    action varchar,
    actor varchar,
    row_hash varchar,
    prev_hash varchar,
    created_at timestamp NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_entity_idx ON audit_trail (entity, entity_id);
