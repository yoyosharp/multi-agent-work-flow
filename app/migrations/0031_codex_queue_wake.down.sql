-- Down: remove Codex queue wake columns, config, template line (0031).
UPDATE agent_roles
SET template = replace(template, E'\n\nCodex sessions: pass session_id (your Codex thread/session UUID) to declare_role / register_agent when you know it. The daemon queues wake messages into that session (codex queue) when notices or inbox entries are pending for you, so an idle-blocked Codex session wakes without a human poke; on a wake message, pull get_notices and get_inbox, act on pending, and ack what you acted on. Without session_id there is no push wake — you only wake when poked.', ''),
    updated_by = 'system'
WHERE name IN ('plane', 'worker', 'scoper');

DELETE FROM config
WHERE scope = 'global' AND project_id IS NULL
  AND config_key IN ('codex_queue_wake', 'codex_binary_path');

ALTER TABLE agents DROP COLUMN IF EXISTS wake_pending_key;
ALTER TABLE agents DROP COLUMN IF EXISTS wake_queue_count;
ALTER TABLE agents DROP COLUMN IF EXISTS wake_last_queued_at;
ALTER TABLE agents DROP COLUMN IF EXISTS session_id;
