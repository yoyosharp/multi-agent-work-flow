-- 0031_codex_queue_wake — daemon push wake for Codex agents (2026-12-22).
-- Codex has no in-session scheduler; heartbeat job 2 queues a message
-- into the agent's live session (codex queue --thread <session_id>).
-- session_id is captured at declare/register; wake_* columns persist
-- event-driven delivery state across daemon restarts (once per
-- pending-signature change, no backoff). Config: codex_queue_wake
-- (default on), codex_binary_path (empty = PATH lookup). Seeds carry
-- the same template line + config defaults.

ALTER TABLE agents ADD COLUMN IF NOT EXISTS session_id varchar;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS wake_last_queued_at bigint;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS wake_queue_count int NOT NULL DEFAULT 0;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS wake_pending_key varchar;

INSERT INTO config (config_key, scope, project_id, config_value,
                    created_at, created_by, updated_at, updated_by)
SELECT 'codex_queue_wake', 'global', NULL, 'true'::jsonb,
       COALESCE((SELECT MAX(updated_at) FROM config), 0), 'system',
       COALESCE((SELECT MAX(updated_at) FROM config), 0), 'system'
WHERE NOT EXISTS (
    SELECT 1 FROM config
    WHERE scope = 'global' AND project_id IS NULL
      AND config_key = 'codex_queue_wake'
);

INSERT INTO config (config_key, scope, project_id, config_value,
                    created_at, created_by, updated_at, updated_by)
SELECT 'codex_binary_path', 'global', NULL, '""'::jsonb,
       COALESCE((SELECT MAX(updated_at) FROM config), 0), 'system',
       COALESCE((SELECT MAX(updated_at) FROM config), 0), 'system'
WHERE NOT EXISTS (
    SELECT 1 FROM config
    WHERE scope = 'global' AND project_id IS NULL
      AND config_key = 'codex_binary_path'
);

UPDATE agent_roles
SET template = template || E'\n\nCodex sessions: pass session_id (your Codex thread/session UUID) to declare_role / register_agent when you know it. The daemon queues wake messages into that session (codex queue) when notices or inbox entries are pending for you, so an idle-blocked Codex session wakes without a human poke; on a wake message, pull get_notices and get_inbox, act on pending, and ack what you acted on. Without session_id there is no push wake — you only wake when poked.',
    updated_by = 'system'
WHERE name IN ('plane', 'worker', 'scoper')
  AND template NOT LIKE '%Codex sessions: pass session_id%';
