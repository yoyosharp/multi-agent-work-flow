# Board BFF builder guide v7 — 2027-01-02

Phase 5 delivered cf1a7e0. Full legacy action parity. This guide:
Phase 6 polish/perf + merge incoming v7.0.x + Phase 7 cutover.
Contract v1 frozen; additions from merge get contract v2 Fn list,
no silent contract edit.

## Step 0: merge incoming (before cutover, ruling: merge first)

Frozen base c7d0a7b/0048 -> application-driven 1c5d610/0059,
13 commits, 92 files +11822/-811, all included:
02a289f intake/charter, cleanup C, board /forms preview (0049-0051);
1be7dc0 MCP role filter; b8db851 agent_live; d71f490 guard/wake/
spawn boundary/windows prompt/role activation (0052); 21ad284 boot
guard; d4a7046 parallel review/missing-artifact/stuck wake (0053);
b67c58c actor handoff/ETA/token cost (0054); 6bf1614 ratify once;
ae6c994 project_notes + conftest DSN refusal (0055); 12b221b
supersede narrowed (0056); 620c3f5 spawn-by-order (0057); 28be025
pause wake + prompt-audit forms feature v6 (0058); 1c5d610 template
sync authoritative seed (0059).
Conflict hotspots, resolve keeping BOTH behaviours:
- board.py /forms preview + intake/charter vs BFF screens: legacy
  keeps working behind --legacy; BFF gains forms read surface +
  goal/charter card via contract v2 Fn, or explicit Fn deferral
  with human ruling. No silent drop.
- templates/forms versions: granted tasks keep recorded version;
  seed authoritative, template hash drift check stays.
- daemon boot guard + boot spawning BFF; role filter 22/37 tools;
  project_notes in settings/project DTOs; ETA/actor/token-cost
  categories in task/dashboard DTOs.
After merge: full suite/selftest/eval exact numbers, BFF+FE tests,
Playwright campaign scratch only. Migrations 0049-0059 applied
scratch DB from 0048 snapshot, drift empty.

## Phase 6 polish/perf

Dashboard payload size, task-list query count no N+1, SSE 3s poll
load measured then tuned, artifact caps, bundle size recorded.
Parity checklist: every legacy route/action mapped BFF equivalent
or dropped with human ruling.

## Phase 7 cutover

workflow-app board/boot serve BFF default 8791; legacy --legacy
soak switch; README/install: deps, FE build provenance, ports,
rollback. Per-node pull/update/restart checklist; work-PC Python/
Node spike still gate for that node, never claimed verified.
Rollback drill: --legacy serves, BFF stops cleanly.
Exit: user-verified one real node. Legacy removal separate later
decision. Push/merge/tag human calls.

## Post-cutover v7.1 queue (design only, NOT merge scope)

Areas/tracks (5 areas, 1 worker/task-area), shared artifact storage
+ claim handoff, task-form binding/switch + backup/full revert,
flow design editor, templates/copy, explicit handoff tool (pure-
write submits, wakes explicit events), form target-harness variants
+ parity lint (ETA Codex-only), notice batch/lease, prompt-audit
parts 2-3 (audit after form change; declaration lifecycle draft),
audit logging per tool call, areas:add. Builder dismissed after
catch-up per human ruling; upgrades handled with Muse like v7.0.

Checkpoints: merge, contract-v2 Fn list, perf, cutover, campaign,
real-node verify. Plan adjudication before approval.
