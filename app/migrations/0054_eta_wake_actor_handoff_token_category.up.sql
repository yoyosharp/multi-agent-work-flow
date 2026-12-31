-- 0054: actor handoff no-skip + ETA wake registration (heartbeat
-- eta_seconds/awaiting, grace/backoff nudge, ETA as liveness) +
-- token calculation redesign (classifier category, cold misses).
ALTER TABLE agents ADD COLUMN IF NOT EXISTS wake_eta_at bigint;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS wake_awaiting varchar;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS wake_eta_set_at bigint;
ALTER TABLE token_usage ADD COLUMN IF NOT EXISTS category varchar NOT NULL DEFAULT 'workflow';
ALTER TABLE token_usage ADD COLUMN IF NOT EXISTS cold_miss_calls bigint NOT NULL DEFAULT 0;
ALTER TABLE token_usage DROP CONSTRAINT IF EXISTS token_usage_pkey;
ALTER TABLE token_usage ADD PRIMARY KEY (node_id, harness, session_id, day_epoch, category);
UPDATE agent_roles SET template =
 replace(replace(replace(replace(template,
  'Intake + charter are plane-owned:',
  'Actor handoff: finish only your phase, transition to the next actor, then wait for their claim/action — never skip or do the next phase. Intake + charter are plane-owned:'),
  'Register your wake at boot.ladder rung.',
  'Register your wake at boot. Parallel wait: heartbeat(eta_seconds=<expected>, awaiting=<artifact/label>) registers a wake point; extend it if still running.'),
  'Evidence anchors bind you: close needs declared evidence by pointer (SHA/path/excerpt).

', ''),
  'Domain guard: no secrets / settings / hooks writes; no rm -rf, force-push, or curl except localhost; no raw kill.',
  'Domain guard: no secrets/settings/hooks writes; no rm -rf/force-push/curl (localhost ok); no raw kill.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(replace(template,
  'While WAITING_FOR_REVIEW, check required artifacts',
  'Actor handoff: finish only your phase; never skip/do the next actor''s phase. Parallel wait: heartbeat(eta_seconds=<expected>, awaiting=<artifact/label>), extend if still running. While WAITING_FOR_REVIEW, check required artifacts'),
  'Domain guard: no secrets / settings / hooks writes; no rm -rf, force-push, or curl except localhost; no raw kill.',
  'Domain guard: no secrets/settings/hooks writes; no rm -rf/force-push/curl (localhost ok); no raw kill.'),
  'If the app is down: all nodes go stale. Do not act on cached state — no claiming, no transitions on stale reads. Discovery reads (codebase, evidence, requirements) are fine; workflow reads (tasks, claims, notices, inbox, qa, review, gates) are blocked. Go idle and tell the human.',
  'App down: all stale; no claims/transitions on cached reads. Discovery reads fine; workflow reads blocked. Idle, tell human.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
