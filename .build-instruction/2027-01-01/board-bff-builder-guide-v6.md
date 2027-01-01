# Board BFF builder guide v6 — 2027-01-01

Phase 4 delivered 51af53d (82 BFF, FE 39, campaign 64/64).
Base frozen, contract v1 frozen, incoming capture stands.

## Step 0: multi-Fn batch fix (unfreeze board_views, scoped)

Defect (Phase 4 campaign): batch with 2+ Fn answers shares pre-batch
findings snapshot in _apply_prepared_slots, last write wins, earlier
Fn verdict lost. Legacy identical. Fix in board_views/commands.py
only: apply Fn answers sequentially against evolving findings state,
whole-batch stale pre-validate and one transaction unchanged.
Tests: 2 Fn FIX+DEFER both persist, waiver only for DEFER, parity
legacy path now diverges intentionally — record as behaviour fix,
not parity break. No other board_views change.

## Phase 5 — Commands: project and settings surface

Contract §4 remaining POST, CSRF+idempotency as Phase 4, human only:
- /projects:register {project_id,name?,areas:[{area_type,path,harness}]}
  same init logic CLI, pre-7.1 single backend area, already-registered
  on this node refused. Non-transactional carve-out named (Phase 1):
  cmd_init owns connection/files; partial-failure state reported
  honestly, no fake rollback claim.
- /projects/{id}/guard:install {area_id,harness} project/area scoped
  only, never global; repo must exist this node else refuse verbatim.
- /settings/mcp:register {harness} global harness config, no project.
- /helpers:bind {pid,harness,project_id} human-declarable only, pid+
  process start identity verified; /helpers:unbind {pid,harness?}
  session falls back plane default. Helper grant stays human action.
- areas:add stays 7.1 (ruled), not built; reserve shape only.
Node-local boundary: no endpoint accepts target node; repo/harness
not on this node refuses cleanly; settings redaction verified.
FE: register form, guard install, MCP register, helper bind/unbind
wired with confirms; success refresh slice; refusals verbatim.

## Verification

Contract+parity tests per endpoint (success/refusal/CSRF/idempotent/
DB-down), node-local refusals, redaction, helper identity mismatch
refusal. Playwright campaign scratch DB/HOME only — register scratch
project, guard install scratch repo, helper bind scratch pid; never
live projects/helpers/8791. Suite exact numbers, drift, build.

Checkpoints: Fn fix, register/guard, mcp/helper, campaign.
Plan adjudication before approval. Work-PC Fn carried. Push human.
