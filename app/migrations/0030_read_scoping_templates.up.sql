-- 0030_read_scoping_templates — read-tool project scoping (2026-12-22).
-- A declared plane/worker reads its declared project only: list_tasks
-- forced to the declared project (explicit other project refused),
-- get_task / notice / inbox detail cross-project refused by name,
-- notices/inbox scoped (task_id IS NULL rows stay visible), status /
-- metrics counts scoped. Undeclared callers stay unscoped. Plane and
-- worker templates gain the discipline line; seeds carry same text.
-- NOTE: Codex queue wake (separate build) may also claim 0030 —
-- coordinate numbering at merge, do not collide.

UPDATE agent_roles
SET template = template || E'\n\nRead scoping: pass your agent_id on read tools (list_tasks, get_task, get_notices, get_inbox, status, metrics) — reads are scoped to your declared project; a cross-project read is refused by name, do not retry around it.',
    updated_by = 'system'
WHERE name IN ('plane', 'worker')
  AND template NOT LIKE '%Read scoping: pass your agent_id%';
