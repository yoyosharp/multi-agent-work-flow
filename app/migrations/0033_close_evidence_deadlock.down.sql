-- 0033 down: remove the close-evidence template line from plane.

UPDATE agent_roles
SET template = replace(template, E'\n\nClose evidence: only tool-check gates (e.g. unit-test-close) produce gate-command close evidence — record it with closecheck before transitioning out of such a phase; transition refuses without it. Human-decision and plane-check phases close on their verdict, no closecheck needed. If a tool-check phase was advanced past without evidence, recover with closecheck(task_id=..., phase=''<earlier phase>'', evidence={...}) — plane-only, audited, idempotent; never raw-edit the DB to unblock a claim.', ''),
    updated_by = 'system'
WHERE name = 'plane'
  AND template LIKE '%Close evidence: only tool-check%';
