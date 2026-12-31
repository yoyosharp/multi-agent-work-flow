# Board BFF builder guide v4 — 2026-12-31

From: Muse, v7.1 design chat. Supersedes v3 for next work; earlier
guides + incoming-capture v1 immutable. Phase 2 delivered 09e3f2c
(415/5, smoke 84/84). Base frozen c7d0a7b/0048, contract v1 frozen.

## Step 0: OpenAPI query parameters (review 311 MINOR)

Declare every runtime query param in OpenAPI (page, per_page, status,
form_id, project_id, area_type, q, cursor, limit, days/range, tab,
task_id, resolver). Regenerate TS client, drift check green, contract
tests assert params present. No shape change.

## Phase 3 — React shell + read screens

Per separation-plan Phase 3. Read-only UI: no command buttons wired
(slot submit, park/cancel, register, helper save = Phase 4; render
disabled/absent, never fake). Legacy board stays authoritative.

- board-fe/: React+TypeScript+Vite, static build served by BFF
  same-origin (Node build-time only). Generated client from
  board-fe/src/api/ is only API surface; no hand-rolled fetch shapes.
- Shell: sticky sidebar (Dashboard/Tasks/Projects/Settings/Helpers),
  theme toggle dark/light, DB-down fail-closed banner (503 state,
  no stale data presented as live), bootstrap CSRF held for Phase 4.
- SSE: GET /api/board/v1/events per contract §5, BFF DB poll 3s
  invalidation (ruled default), FE refetch on event + polling
  fallback; capabilities.sse flips true with test. Read-only.
- Screens: Dashboard (KPI strip, node pause, pending gates, summary,
  ledger, control, status), Task list route (filters/search/pagination
  25/100), Task detail (human-readable goal/charter summary card +
  collapsible full, phase swimlane/stepper actor-labelled, slots read
  state author/filled_by, artifacts modal raw markdown renderer raw
  HTML disabled, trace lazy), Projects, Settings, Helpers (health
  read state), Pending area, Forms placeholder route reserved
  (incoming /forms preview not in base — no fake data).
- Design: Stitch patterns not skin — dense hairline grid, status
  pills with counts, phase cards click-to-modal, KPI strip, restraint.
  Fix legacy baseline defects: sticky nav, no 1280px gutter waste,
  task table no 3-4 line wrap, goal card full width, phase grid even,
  WAITING_FOR_REVIEW label unclipped, settings/helpers full width.
- Unknown enums render as-is; epoch seconds formatted client-side;
  area/tracks DTO fields rendered (implicit backend track) so 7.1
  multi-track needs no redesign.

## Verification

- Vitest + React Testing Library component tests; typecheck; build
  reproducible (lockfile committed, exact node/npm versions recorded).
- Playwright (Chromium) UI smoke campaign, not waive: BFF+FE scratch
  port beside legacy same scratch DB, screenshot parity per surface
  vs legacy baseline notes, navigation/filter/modal/theme/DB-down
  banner. Install recorded like Phase 0 spike; work-PC unverified Fn.
- Existing suite green exact numbers; client drift check; import
  guard still green (FE deps never enter Python package).

## Working agreement (unchanged)

Task branch/worktree, review-subagent verdicts, delivery cherry-pick,
push human call. Plan adjudication available before plan-approval.
Checkpoints via human: step0 client, shell+dashboard, detail, smoke.
