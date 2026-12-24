-- v7.0.6 fix1: boot list, severity verdict, slotted guide (idempotent append)
UPDATE agent_roles SET template = template || $p$ Boot list: list_tasks(agent_id) unfiltered + status(agent_id) aggregate cross-check; name mismatch, never report filtered list as fleet. Severity auto-verdict: BLOCKER/MAJOR open=FAIL, MINOR/LOW/INFO=PASS+Fn, contested/waiver Fn filled_by before PASS. Slotted: human>gate>form>template>skill pointer; missing/conflict surface, never guess.$p$,
 workflow_version='7.0.6', updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane' AND template NOT LIKE '%Boot list:%';
UPDATE agent_roles SET template = template || $p$ Severity: BLOCKER/MAJOR=FAIL route fix; MINOR/LOW/INFO=PASS+Fn; known-shortage waiver Fn filled_by. Slotted: human>gate>form>template>skill; missing/conflict surface, never guess.$p$,
 workflow_version='7.0.6', updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker' AND template NOT LIKE '%Severity: BLOCKER%';
