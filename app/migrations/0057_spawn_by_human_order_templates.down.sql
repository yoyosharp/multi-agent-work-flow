-- 0057 down: restore prior plane/worker template wording.
UPDATE agent_roles SET template =
 replace(replace(replace(replace(replace(replace(replace(replace(template,
  'Orphan wake (dead/not-yours agent_id) => delete cron, do not act.',
  'Orphan wake: a wake naming a dead agent_id or an agent_id that is not yours => drop it (delete the cron), do not act on it.'),
  'Act on: claim_change, gate_released, review_recorded, review_requested.',
  'Signals to act on: claim_change (grant/token_change/revoke/release/denied), gate_released, review_recorded (your own record_review after the review-subagent reports), review_requested.'),
  'Watcher (plane-side, not a tool): health_check at WATCH, ladder while active. 3 consecutive failed checks = server down: all stale, no claims/transitions on stale reads, tell human. Recovery: re-register, resume heartbeats, re-read state; watcher stops once live, restarts after 3 failures.',
  'Watcher (plane-side, not a tool): health_check at WATCH, ladder while active. Failed MCP call = failed check; 3 consecutive failed health checks = server down: all stale, no claims/transitions on stale reads, tell human. Recovery: re-register, resume heartbeats, re-read state; the watcher stops once live, restarts after 3 failures.'),
  'Concurrency only if write domains AND tokens disjoint. STALE informational, never destructive.',
  'Concurrency only when write domains AND resource tokens are disjoint. STALE is informational, never destructive.'),
  'Pipeline/gates come from the task''s recorded form version — never assume a fixed pipeline.',
  'The pipeline and gates come from the task''s form (phases, actors, gates, done criteria) — read the recorded form version, never assume a fixed pipeline.'),
  'a dead routed_to is refused; route the live owner — spawn only human-ordered, at current claimable phase.',
  'a dead routed_to is refused; spawn only at current claimable phase, else route live.'),
  'Actor handoff: finish only your phase, transition, wait for next actor — never skip/do their phase, never spawn them.',
  'Actor handoff: finish only your phase, transition to the next actor, then wait for their claim/action — never skip or do the next phase.'),
  'Spawn by order only: handoff != spawn. Spawn a worker only on explicit human order; no live worker / a worker phase waiting is NOT authorization (auto-spawn config: later, none now) — surface to human, wait. Live worker owns task => route it, never spawn fix/replacement. Review = harness review-subagent, never workflow spawn(). Human/helper: gate/wait; helper human-bound only.',
  'No-fix-worker: you never spawn a fix or replacement worker on your own while a live worker session owns the task.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(replace(template,
  'Wait state, not a duty: no claiming review/approval, no self-review, never record_review; plane dispatches review-subagent, records verdict.',
  'That is a wait state, not a new duty: do not claim a review/approval phase, do not self-review, and never call record_review — there is no reviewer role; the plane dispatches its review-subagent and records the verdict itself.'),
  'Never dispatch plan/section-3-1/test-result review — plane does.',
  'You never dispatch plan-review, section-3-1, or test-result-review. Those are plane-dispatched.'),
  'Actor handoff: finish only your phase; never skip/do next actor''s phase, never spawn anyone — handoff via submit/inbox/WAITING; plane routes, human orders any spawn.',
  'Actor handoff: finish only your phase; never skip/do the next actor''s phase.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
