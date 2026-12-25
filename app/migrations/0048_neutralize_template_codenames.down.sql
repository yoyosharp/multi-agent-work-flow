UPDATE agent_roles SET template = replace(template, 'Close adjudication discipline:', 'Close adjudication discipline (T1a incident, 2026-12-25):') WHERE name='plane';
UPDATE agent_roles SET template = replace(template, 'Manual-test evidence contract:', 'Manual-test evidence contract (T1a incident, 2026-12-25):') WHERE name='worker';
