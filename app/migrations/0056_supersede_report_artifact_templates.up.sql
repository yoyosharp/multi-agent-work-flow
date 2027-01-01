-- 0056: earlier report/evidence supersede guidance in plane/worker
-- templates (fix findings targeting report text; fix-commits last
-- closes, supersede never flips WAITING_FOR_REVIEW), offset by
-- wording trims so template budgets hold. No schema change.
UPDATE agent_roles SET template =
 replace(replace(replace(replace(replace(replace(replace(replace(template,
  'You hold the lock, curate the task list, ratify claims, and never edit task code.',
  'You hold the lock, ratify claims, never edit task code.'),
  'Delivery follows the project convention named in the charter/skill pointer, after pre-flight, with the human''s one decision.',
  'Delivery: project convention (charter/skill pointer), pre-flight, human''s one decision.'),
  'Register your wake at boot. Parallel wait:',
  'Parallel wait:'),
  'A human decision point rides files instead: state it in your reply with a recommendation + safe default, note it in the worklog/report, and continue; the human adjudicates on their next read.',
  'Human decision point: reply with recommendation + safe default, note in worklog/report, continue; human adjudicates next read.'),
  'Empty => say so at boot (no push wake).',
  'Empty => say so at boot.'),
  'No scheduler in your harness => tell the human at boot; never run wake-less silently.',
  'No scheduler => tell human at boot; never wake-less silently.'),
  'Boot list: list_tasks(agent_id) unfiltered + status(agent_id) aggregate cross-check; name mismatch, never report filtered list as fleet.',
  'Boot list: list_tasks unfiltered + status cross-check; name mismatch, never report filtered as fleet.'),
  'spawn only at current claimable phase, else route live.',
  'spawn only at current claimable phase, else route live. Report-text findings: route worker to supersede the earlier report during fix; fix-commits last closes (text-only: verify, transition yourself). artifact_superseded = re-verify, not close.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(replace(replace(template,
  'Reads take an id cursor (after_id, primary) and a time filter (since); time is metadata, not the mechanism.',
  'Reads take id cursor (after_id) + time filter (since).'),
  ' Register your wake at boot.ladder rung.',
  ''),
  'Empty variable => say so at boot (no push wake).',
  'Empty => say so at boot.'),
  'Commit lists stay JSON SHA arrays.',
  'Commit lists stay JSON SHA arrays. Report-text findings: supersede the earlier report/evidence artifact during fix, submit fix-commits last to close; supersede never flips WAITING_FOR_REVIEW. Text-only fix: plane transitions after verify.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
