-- 0057: spawn-by-human-order only (handoff != spawn; no live worker
-- is not authorization, auto-spawn config later/none now) in
-- plane/worker templates, offset by wording trims. No schema change.
UPDATE agent_roles SET template =
 replace(replace(replace(replace(replace(replace(replace(replace(template,
  'No-fix-worker: you never spawn a fix or replacement worker on your own while a live worker session owns the task.',
  'Spawn by order only: handoff != spawn. Spawn a worker only on explicit human order; no live worker / a worker phase waiting is NOT authorization (auto-spawn config: later, none now) — surface to human, wait. Live worker owns task => route it, never spawn fix/replacement. Review = harness review-subagent, never workflow spawn(). Human/helper: gate/wait; helper human-bound only.'),
  'Actor handoff: finish only your phase, transition to the next actor, then wait for their claim/action — never skip or do the next phase.',
  'Actor handoff: finish only your phase, transition, wait for next actor — never skip/do their phase, never spawn them.'),
  'a dead routed_to is refused; spawn only at current claimable phase, else route live.',
  'a dead routed_to is refused; route the live owner — spawn only human-ordered, at current claimable phase.'),
  'The pipeline and gates come from the task''s form (phases, actors, gates, done criteria) — read the recorded form version, never assume a fixed pipeline.',
  'Pipeline/gates come from the task''s recorded form version — never assume a fixed pipeline.'),
  'Concurrency only when write domains AND resource tokens are disjoint. STALE is informational, never destructive.',
  'Concurrency only if write domains AND tokens disjoint. STALE informational, never destructive.'),
  'Watcher (plane-side, not a tool): health_check at WATCH, ladder while active. Failed MCP call = failed check; 3 consecutive failed health checks = server down: all stale, no claims/transitions on stale reads, tell human. Recovery: re-register, resume heartbeats, re-read state; the watcher stops once live, restarts after 3 failures.',
  'Watcher (plane-side, not a tool): health_check at WATCH, ladder while active. 3 consecutive failed checks = server down: all stale, no claims/transitions on stale reads, tell human. Recovery: re-register, resume heartbeats, re-read state; watcher stops once live, restarts after 3 failures.'),
  'Signals to act on: claim_change (grant/token_change/revoke/release/denied), gate_released, review_recorded (your own record_review after the review-subagent reports), review_requested.',
  'Act on: claim_change, gate_released, review_recorded, review_requested.'),
  'Orphan wake: a wake naming a dead agent_id or an agent_id that is not yours => drop it (delete the cron), do not act on it.',
  'Orphan wake (dead/not-yours agent_id) => delete cron, do not act.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(replace(template,
  'Actor handoff: finish only your phase; never skip/do the next actor''s phase.',
  'Actor handoff: finish only your phase; never skip/do next actor''s phase, never spawn anyone — handoff via submit/inbox/WAITING; plane routes, human orders any spawn.'),
  'You never dispatch plan-review, section-3-1, or test-result-review. Those are plane-dispatched.',
  'Never dispatch plan/section-3-1/test-result review — plane does.'),
  'That is a wait state, not a new duty: do not claim a review/approval phase, do not self-review, and never call record_review — there is no reviewer role; the plane dispatches its review-subagent and records the verdict itself.',
  'Wait state, not a duty: no claiming review/approval, no self-review, never record_review; plane dispatches review-subagent, records verdict.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
