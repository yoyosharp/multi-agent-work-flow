-- 0034 down: remove the reviewer role row (only when no agent holds
-- it — agents.role FKs agent_roles), the ladder/reviewer template
-- paragraphs, restore the worker record_review mention, and drop the
-- A-slot author/filled_by columns. Idempotent.

UPDATE agent_roles
SET template = replace(template, E'\n\nLadder ascent (mechanical, no discretion): any state-mutating tool call => re-register your wake HOT (every 3 minutes, */3) before your next reply. Step down only on no-change checks: WATCH every 10 minutes after BACKOFF_AFTER 3 no-change checks, then IDLE every 30 minutes (NOT hourly). IDLE is 30 minutes — never hourly, never sit at 3 minutes overnight.', ''),
    updated_by = 'system'
WHERE name IN ('plane', 'worker')
  AND template LIKE '%Ladder ascent (mechanical%';

UPDATE agent_roles
SET template = replace(template, E'\n\nReviewer role: reviews are recorded by the reviewer role, never a worker. Reserve the slot with request_review(task_id, phase) — the notice goes to recipient_role=''reviewer'' and carries review_id — then spawn(role=''reviewer'', task_id, phase) binds that slot (duplicate keyed by review_id; no-fix-worker and holding-claim checks are skipped, review runs while the impl worker is live). The reviewer is slot-bound and never claims. The record_review notice names the recorder; verify recorder != phase author before transition (the app refuses author-conflict recording as backstop). A human board/CLI reviewer spawn creates the slot itself when none is pending.', ''),
    updated_by = 'system'
WHERE name = 'plane'
  AND template LIKE '%Reviewer role: reviews are recorded%';

UPDATE agent_roles
SET template = replace(template,
        'send_inbox, ask_qa, heartbeat',
        'send_inbox, ask_qa, record_review, heartbeat'),
    updated_by = 'system'
WHERE name = 'worker'
  AND template LIKE '%send_inbox, ask_qa, heartbeat%';

DELETE FROM agent_roles
WHERE name = 'reviewer'
  AND NOT EXISTS (SELECT 1 FROM agents WHERE role = 'reviewer');

ALTER TABLE qa DROP COLUMN IF EXISTS author;
ALTER TABLE qa DROP COLUMN IF EXISTS filled_by;
ALTER TABLE decisions DROP COLUMN IF EXISTS author;
ALTER TABLE decisions DROP COLUMN IF EXISTS filled_by;
ALTER TABLE reviews DROP COLUMN IF EXISTS author;
ALTER TABLE reviews DROP COLUMN IF EXISTS filled_by;
ALTER TABLE slot_attempts DROP COLUMN IF EXISTS author;
ALTER TABLE slot_resolutions DROP COLUMN IF EXISTS author;
ALTER TABLE slot_resolutions DROP COLUMN IF EXISTS filled_by;
