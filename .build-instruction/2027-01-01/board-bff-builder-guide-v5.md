# Board BFF builder guide v5 — 2027-01-01

From: Muse, v7.1 design chat. Phase 3 delivered 38d859e (432/5,
Playwright 46/46). Base frozen c7d0a7b/0048, contract v1 frozen,
incoming-capture v1 stands.

## Phase 4 — Commands: task and gate surface

Per separation-plan Phase 4 + contract §4. Writes go through Phase 1
command services with human_caller only; BFF routes thin; audit/
ledger/notices equal legacy. Project/settings commands = Phase 5
(register, areas:add, guard install, mcp register, helper bind/unbind
stay unwired).

Endpoints (POST, JSON, CSRF header, Idempotency-Key accepted):
- /tasks/{id}/slots:submit — one transaction, whole-batch stale
  pre-validate base_updated_at -> 409 stale_slot zero partial writes;
  Qn RELEASED notice, Fn DEFER waiver, Dn fill+release, parked resumes.
- /gates:fill-release, /gates/{decision_id}/release
- /tasks/{id}/park (refused live claim), /resume, /cancel (audited
  human-only override; all other commands deny on cancelled task)
- /tasks/{id}/spawn — this node only; DB intent in transaction,
  process launch outside (Phase 1 Fn resolution); refused paused /
  live worker owns (task,area) / phase not claimable; duplicate-spawn
  refusal verbatim.
- /pending-area/{id}/promote, /dismiss — explicit human only.
- /node/pause, /node/resume — this node; pause never refuses human.
Not endpoints: claim/transition/grant/ratify/create/delete/override.

Security/concurrency:
- CSRF: bootstrap token cookie+header compare, mismatch 403
  csrf_failed; Host/Origin/body-cap middleware unchanged; no CORS.
- Idempotency: in-memory 10-min dedupe (ruled) + domain checks;
  replay returns original result, no double ledger/audit/notice.
- One error shape; refusal reasons verbatim from services; DB-down
  503 fail-closed, commands roll back, FE shows banner not success.
- Author never fills own slot via board except human override path
  as contract/Phase1 semantics; filled_by=human recorded.

FE:
- Slot editors grouped area/phase, one Submit batch, no autosave;
  stale 409 shows diff (current vs yours) + re-submit with fresh base.
- Gate fill/release, park/resume/cancel (confirm + reason where
  legacy has it), spawn, pending promote/dismiss, node pause/resume
  wired; success refreshes slice via SSE/refetch, no full reload.
- Disabled-with-reason from TaskActions; cancelled task read-only.

## Verification

- Command contract tests: success/refusal verbatim/stale rollback/
  idempotent replay/CSRF fail/DB-down rollback per endpoint family;
  audit/ledger/notice parity vs legacy on scratch DB.
- FE RTL: one-Submit, stale diff, confirm flows; Playwright campaign
  beside legacy same scratch DB: submit Qn/Fn/Dn, gate release,
  park/resume, cancel, spawn refusal (paused), pending decide,
  node pause/resume; screenshots; never 8791, scratch tasks only —
  no commands against live DB/tasks.
- Suite exact numbers, client drift, typecheck/build reproducible.

## Working agreement

Checkpoints via human: slots+CSRF/idempotency, gates/park/cancel/spawn,
FE wiring, campaign. Plan adjudication before plan-approval.
Work-PC shapes unverified Fn. Push human call.
