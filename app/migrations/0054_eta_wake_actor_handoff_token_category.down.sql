-- 0054 down: restore prior templates, drop ETA/category columns.
UPDATE agent_roles SET template =
 replace(replace(replace(replace(template,
  'Actor handoff: finish only your phase, transition to the next actor, then wait for their claim/action — never skip or do the next phase. Intake + charter are plane-owned:',
  'Intake + charter are plane-owned:'),
  'Register your wake at boot. Parallel wait: heartbeat(eta_seconds=<expected>, awaiting=<artifact/label>) registers a wake point; extend it if still running.',
  'Register your wake at boot.ladder rung.'),
  'Domain guard: no secrets/settings/hooks writes; no rm -rf/force-push/curl (localhost ok); no raw kill.',
  'Domain guard: no secrets / settings / hooks writes; no rm -rf, force-push, or curl except localhost; no raw kill.'),
  'The pipeline and gates come from the task''s form',
  'Evidence anchors bind you: close needs declared evidence by pointer (SHA/path/excerpt).

The pipeline and gates come from the task''s form'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(replace(template,
  'Actor handoff: finish only your phase; never skip/do the next actor''s phase. Parallel wait: heartbeat(eta_seconds=<expected>, awaiting=<artifact/label>), extend if still running. While WAITING_FOR_REVIEW, check required artifacts',
  'While WAITING_FOR_REVIEW, check required artifacts'),
  'Domain guard: no secrets/settings/hooks writes; no rm -rf/force-push/curl (localhost ok); no raw kill.',
  'Domain guard: no secrets / settings / hooks writes; no rm -rf, force-push, or curl except localhost; no raw kill.'),
  'App down: all stale; no claims/transitions on cached reads. Discovery reads fine; workflow reads blocked. Idle, tell human.',
  'If the app is down: all nodes go stale. Do not act on cached state — no claiming, no transitions on stale reads. Discovery reads (codebase, evidence, requirements) are fine; workflow reads (tasks, claims, notices, inbox, qa, review, gates) are blocked. Go idle and tell the human.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
DELETE FROM token_usage WHERE category <> 'workflow';
ALTER TABLE token_usage DROP CONSTRAINT IF EXISTS token_usage_pkey;
ALTER TABLE token_usage ADD PRIMARY KEY (node_id, harness, session_id, day_epoch);
ALTER TABLE token_usage DROP COLUMN IF EXISTS cold_miss_calls;
ALTER TABLE token_usage DROP COLUMN IF EXISTS category;
ALTER TABLE agents DROP COLUMN IF EXISTS wake_eta_set_at;
ALTER TABLE agents DROP COLUMN IF EXISTS wake_awaiting;
ALTER TABLE agents DROP COLUMN IF EXISTS wake_eta_at;
