# Reporting instructions

Use this file for worker phase reports, control-plane summaries, and usage
analyses. Keep reports short enough for the control plane to coordinate across
tasks; link detailed evidence instead of copying it into summaries.

## 1. Worker phase report

**On a worker finishing or blocking a phase** (the control plane needs the result and next decision without inheriting the worker's full task context): write `.history/<task-slug>/report.md` with:

1. **Task and purpose:** one sentence from the brief.
2. **Outcome:** DONE, PARTIAL, or BLOCKED; state the reason for PARTIAL/BLOCKED.
3. **Acceptance results:** each brief criterion as PASS, FAIL, or NOT RUN, with
   a path to supporting evidence.
4. **Discovery and changes:** only findings that affected the approach; changed
   areas and commit SHAs.
5. **Tests:** case, expected result, actual result, verdict, and evidence path.
   Keep detailed commands and outputs in the task's evidence files.
6. **Deviations and risks:** unresolved assumptions, failures, and their impact.
7. **Next action:** the specific decision or phase needed from the plane.

Do not paste source files, full logs, or repeated context into the report. Keep
the worklog incremental and use the report as the phase summary. Preserve the
brief's acceptance scope; flag missing or conflicting direction for the plane.

## 2. Successor handoff

**On a worker session ending before its phase is complete** — the handoff shape (goal/discoveries/decisions/state/next action + method-footprint trace) and resume behavior live in [close duties](worker-close.md#successor-handoff-full-shape): single home, loaded at the moment of writing the CLOSE entry.

## 3. Control-plane summary

**On the human asking for status across tasks or a worker report changing** (the plane coordinates tasks, not their implementation detail): read worker reports first and summarize each task with its purpose,
status, acceptance outcome, key blocker/risk, next action, and report link. Keep
the summary cross-task and concise. Open detailed evidence only to resolve a
conflict, verify a disputed result, or make a decision the report cannot support.
At IN_REVIEW, include the worker's method + case-derivation trace alongside the
diff summary. When a footprint shows a skip followed by a miss, record it as a
candidate project-memory entry — proven patterns (a few rounds) graduate into
the project's checklist/memory; unproven ones stay observations, never boot rules.

**Extraction contract** (task finish, or commit to the delivery branch —
whichever comes first): promote *extracted insight* (silent contracts,
state-machine semantics, cross-file decisions) to persistent memory; leave
*issue data* (fixtures/UUIDs, diffs, SHAs, line numbers, test outcomes, debug
traces) in `.history/`. Test: "if `.history/` were deleted, would this still
be correct and useful?"

## 4. Token-usage and phase reports

**On reporting consumption by phase or evaluating a workflow change** (a phase comparison describes differences; it does not by itself measure efficiency):

- State whether the report is a **phase profile** or an **efficiency evaluation** — an efficiency evaluation additionally defines its measure and compares comparable windows under a fixed collection + attribution method.
- Give the time window, session/task IDs, roles, phase definitions, data source, attribution method (how mixed-purpose turns count), and per-phase fresh/cached/output/turns/compactions with every rate's denominator defined; reconcile totals.
- Separate observed data from interpretation; mark missing data and limits; no category is waste without a defined baseline.
- Any number cited again gets a row in [metrics.md](metrics.md) (value, recompute command, scope, date, limits) — adding/citing rules live there.
