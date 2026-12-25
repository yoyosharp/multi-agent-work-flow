# Board BFF builder guide v1 — 2026-12-25

From: Muse, v7.1 design chat (branch owner: board/fastapi-react-bff)
To: board-bff plane / workers / helper on the user's machine
Base: application-driven c7d0a7b (v7.0.6 fix1, migrations through 0048)
merged into this branch 2026-12-25. Guide files are versioned and
immutable: corrections land as a new dated file, never an edit here.

## What changed in the base since Phase 0 started (41eba9f, 0036)

- Form v2 (feature/bugfix/review): actor per step, step_id, typed
  artifacts, explicit FAIL edges, fix loops back to code-review,
  diff-anchored review, WAITING_FOR_REVIEW, pending area.
  In-flight feature tasks keep their original form version; read
  form_version per task. Bugfix/review migrate to v2.
- Reviewer role REMOVED. Reviews are plane-spawned review-subagents
  (harness subagent, never workflow spawn), read-only, verdict/Fn only.
  Severity auto-verdict: BLOCKER/MAJOR no PASS; MINOR/LOW/INFO PASS+Fn;
  contested/waiver Fn judged by plane/human. Verdict binds base/head
  commit; new commit invalidates stale PASS.
- Cancel: human order only, overrides all process; tools deny on a
  cancelled task naming the order.
- Shutdown: finish atomic task, write handoff, clear cron, deregister;
  no successor interference. Force deregister is human-only.
- Artifacts inline-only in DB via submit_artifact, never worktree
  files. Non-artifact files: 0.scratch/ (gitignored). Large evidence:
  excerpt + hash/path inline, raw in 0.scratch/.
- Close semantics: closeproof temporal scoping, CAMPAIGN evidence set,
  get_artifact tool (37 tools / 10 resources).
- Directive scoping: worker instructions carry only claimable-phase
  duty; invalid-transition block = surface exact refusal, stop arc,
  never work around.

## Board BFF rulings that still stand

- Central DB only, no central app server; each node runs on host
  resources. Board = per-node FastAPI + React BFF.
- FastAPI/Pydantic confined to BFF adapter; services/MCP/CLI/daemon
  framework-free; routes thin; writes through shared services.
- Contract: docs/board-bff/endpoint-contract.md (screen-shaped reads,
  named commands, no claim/transition/grant endpoints, CSRF/Host,
  idempotency + stale-slot concurrency, SSE invalidation).
  Additions: WAITING_FOR_REVIEW status, pending area surface, cancel
  as audited human board command, step_id in DTOs, slot author +
  filled_by rendered uniformly.
- Install spike gates the stack: clean-venv FastAPI/Uvicorn/Pydantic
  on Windows + work-PC shape, pinned versions; failure = stdlib BFF,
  same contract.
- Per-tool-call logging is planned (v7.1 plan Phase 6), not Phase 0:
  async bounded queue, DB audit truth, 30-day configurable retention.
  No proxy.

## Working agreement

- Task branches/worktrees off board/fastapi-react-bff; merge back
  after review. Push of this branch and any merge to main or
  application-driven are the human's separate calls.
- Reports to Muse: helper report per milestone (task ID, phase,
  gates, Qn/Fn/Dn, exact test numbers, judgment calls, verbatim
  refusals). Muse verifies against pushed diffs and returns findings
  through the human; builder fixes, Muse re-verifies.
- Per machine after this merge: pull, workflow-app update through
  0048, drift-repair, restart daemon, fresh boots.
