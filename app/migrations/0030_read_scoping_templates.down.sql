-- Down: remove the read-scoping line (0030).
UPDATE agent_roles
SET template = replace(template, E'\n\nRead scoping: pass your agent_id on read tools (list_tasks, get_task, get_notices, get_inbox, status, metrics) — reads are scoped to your declared project; a cross-project read is refused by name, do not retry around it.', ''),
    updated_by = 'system'
WHERE name IN ('plane', 'worker');
