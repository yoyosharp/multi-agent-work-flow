-- 0032_codex_thread_id_capture — session_id capture instruction
-- (2026-12-22). 0031 said pass session_id "when you know it"; a Codex
-- agent does not carry its thread UUID in context, so it declared
-- without and the queue wake never fired. Codex sets CODEX_THREAD_ID
-- in every shell tool command's environment; capture there. Template
-- replace only, idempotent; seeds + declare skills carry same wording.

UPDATE agent_roles
SET template = replace(template, 'Codex sessions: pass session_id (your Codex thread/session UUID) to declare_role / register_agent when you know it. The daemon queues wake messages into that session (codex queue) when notices or inbox entries are pending for you, so an idle-blocked Codex session wakes without a human poke; on a wake message, pull get_notices and get_inbox, act on pending, and ack what you acted on. Without session_id there is no push wake — you only wake when poked.', 'Codex sessions: before declare_role / register_agent, read your thread UUID from your shell environment (`$CODEX_THREAD_ID`; PowerShell: `$env:CODEX_THREAD_ID`) and pass it as session_id. The daemon queues wake messages into that session (codex queue) when notices or inbox entries are pending for you, so an idle-blocked Codex session wakes without a human poke; on a wake message, pull get_notices and get_inbox, act on pending, and ack what you acted on. If the variable is empty, say so at boot — without session_id there is no push wake, you only wake when poked.'),
    updated_by = 'system'
WHERE name IN ('plane', 'worker', 'scoper')
  AND template LIKE '%Codex sessions: pass session_id%';

UPDATE agent_roles
SET template = template || E'\n\nCodex sessions: before declare_role / register_agent, read your thread UUID from your shell environment (`$CODEX_THREAD_ID`; PowerShell: `$env:CODEX_THREAD_ID`) and pass it as session_id. The daemon queues wake messages into that session (codex queue) when notices or inbox entries are pending for you, so an idle-blocked Codex session wakes without a human poke; on a wake message, pull get_notices and get_inbox, act on pending, and ack what you acted on. If the variable is empty, say so at boot — without session_id there is no push wake, you only wake when poked.',
    updated_by = 'system'
WHERE name IN ('plane', 'worker', 'scoper')
  AND template NOT LIKE '%CODEX_THREAD_ID%';
