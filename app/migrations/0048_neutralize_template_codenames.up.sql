-- Neutralize live-project codenames in role templates (idempotent).
UPDATE agent_roles SET template = replace(template, 'Close adjudication discipline (T1a incident, 2026-12-25):', 'Close adjudication discipline:'),
 workflow_version='7.0.6', updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template = replace(template, 'Manual-test evidence contract (T1a incident, 2026-12-25):', 'Manual-test evidence contract:'),
 workflow_version='7.0.6', updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
