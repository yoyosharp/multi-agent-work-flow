# Board separation plan — v1 (FROZEN, ruled 2026-12-25)

Status: **FROZEN v1** (ruled 2026-12-25). Ruled inputs: per-node FastAPI +
React BFF, central DB only, no central application server, host-device
resources per node (v7.1 plan §0/§8). Companion: ruled endpoint contract v1
(`docs/board-bff/endpoint-contract.md`). Phases, decisions, and sequencing
below are ruled v1 (see §7). Nothing built. Build / version / push remain
separate authorisations.

## 1. Goal and non-goals

Goal: separate the board from the monolithic server-rendered `board.py`
(2,538 lines, stdlib `ThreadingHTTPServer`, manual routing) into a robust
per-node BFF + React FE, without changing workflow semantics: same central
DB, same application services, same human Submit rules, same fail-closed
app-down behaviour, same node-local action boundaries.

Non-goals:

- No generic REST backend, no central BE/BFF, no dispatcher.
- No domain rewrite: claims, gates, slots, pause, spawn, guard rules stay in
  the shared framework-free services. The BFF never writes tables directly.
- No async DB rewrite. Sync endpoints over existing synchronous `psycopg`.
- No new human gates, no autosave, no inferred release.
- Not the 7.1 track schema itself. The contract is area-ready; tracks land
  with the fullstack phases and light up through `capabilities`.

## 2. Target shape

```text
Node (host resources)
├── daemon + MCP server            existing, 127.0.0.1:8792
├── board BFF process              FastAPI/Uvicorn, 127.0.0.1:8791
│   ├── /api/board/v1/*            screen view-models + commands + SSE
│   └── /*                         React static build (same-origin)
├── plane / workers                existing
└── central Postgres               only shared component

workflow_app/
├── (existing domain/services)     framework-free, unchanged contracts
├── board_views/                   extracted view-models + command services
│   ├── dashboard.py  tasks.py  projects.py  settings.py  summary.py
│   └── commands.py                slot submit, gate, park/resume, spawn…
├── bff/                           FastAPI adapter only
│   ├── app.py  routes_*.py  schemas.py  errors.py  security.py  sse.py
│   └── static/                    built React assets (shipped, not built at runtime)
└── board.py                       legacy SSR, kept behind a flag until cutover
board-fe/                          React + TypeScript + Vite source
├── src/api/                       generated client from OpenAPI (committed)
├── src/screens/                   Dashboard, TaskDetail, Projects, Settings
└── src/components/                pills, stepper, slot editors, modal…
```

Defaults (override in a line): same repo/package/version as the app; FE
source in-repo, build output committed or built at package time — never
built on the node at runtime (no Node runtime requirement); BFF as a
separate process supervised by the same boot path, restartable without
touching daemon/MCP.

## 3. Sequencing against 7.1

Recommendation: **board separation lands before the 7.1 track schema**, as
its own version step. Reasons: the BFF contract is area-ready from day one
(`tracks[]`, `area_id`, capabilities), so 7.1 lights up data, not a new UI
stack; and it de-risks the fullstack era by not changing UI stack, schema,
forms, and claim model in one release. Version number is the user's call
(7.0.6 vs folding into 7.1.0).

## 4. Phases

Each phase ends verified; the legacy board stays the default until Phase 7.

### Phase 0 — Install spike + contract freeze

- Clean-venv install of pinned `fastapi`/`uvicorn`/`pydantic` on Windows
  shape and work-PC shape (Python 3.12). Record exact versions.
- Freeze endpoint contract v1 (companion endpoint contract v1; §7 ruled).
- FE build artefact path ruled: package-time build from in-repo source;
  committed static build only if tree-distribution install requires it.
- Exit: install verified or stdlib fallback invoked with the same contract;
  no code depends on an unverified dependency.

### Phase 1 — Extract view-models and command services (no behaviour change)

- Move data assembly out of `board.py` HTML functions into `board_views/`
  returning plain dicts/dataclasses: dashboard, task list/detail, gates,
  summary, ledger, control summary, projects, settings, helpers.
- Move `_submit_slots` and friends into command services with typed inputs,
  one transaction, same notices/ledger/audit writes.
- Legacy SSR board re-renders from the extracted view-models.
- Exit: existing pytest/selftest/eval green; board output unchanged
  (characterisation tests on the extracted shapes).

### Phase 2 — FastAPI BFF, read-only

- `bff/` app factory, security middleware (Host allowlist, CSRF, body cap,
  error shape), bootstrap + all read endpoints from the contract.
- OpenAPI generated; TypeScript client generated and committed; drift check.
- Contract tests: success, refusal, DB-down per endpoint.
- Exit: BFF serves reads on a scratch port beside the legacy board;
  parity check against legacy screens on the same DB.

### Phase 3 — React shell + read screens

- Vite app shell: menu (Dashboard / Projects / Setting), theme toggle,
  fail-closed DB-down banner, SSE invalidation + polling fallback.
- Dashboard (strip, node pause display, task list + filters, pending gates,
  summary, ledger, control summary, status), Task detail (track stepper,
  artifacts modal, slots read state), Projects list, Settings panels.
- Stitch baseline patterns, not skin: dense hairline grid, status pills with
  counts, phase cards, KPI strip, dark palette with toggle.
- Exit: read parity with legacy board; FE typecheck + build reproducible;
  generated-client drift check green.

### Phase 4 — Commands: task and gate surface

- Slot batch submit (optimistic concurrency, idempotency), gate
  fill-release, gate release, park/resume, spawn, node pause/resume.
- FE slot editors grouped by area/phase, one Submit, stale-diff re-submit.
- Exit: command contract tests incl. refusal reasons verbatim, paused-node
  refusals, duplicate-spawn refusal, parked-task resume on submit;
  audit/ledger/notices verified equal to legacy behaviour.

### Phase 5 — Commands: project and settings surface

- Project register (area rows; pre-7.1 single backend area), guard install
  per area, MCP register, helper bind/unbind.
- Node-local boundary tests: actions refuse cleanly when the repo/harness
  is not on this node; no endpoint accepts a target node.
- Exit: full legacy action parity; settings redaction verified.

### Phase 6 — Live updates and polish

- SSE invalidation from BFF DB polling (contract §5); reconnect + polling
  fallback; summary CSV parity; trace lazy-load.
- Performance pass: dashboard payload size, task list query count (no N+1
  per track), artifact content caps.
- Exit: board feels live without manual refresh; DB-down banner correct;
  no polling storm against the central DB (measure, then tune interval).

### Phase 7 — Cutover

- `workflow-app board` / boot serve the BFF by default on 8791; legacy SSR
  behind `--legacy` (or config) for one soak version.
- README/install guide updated: new dependencies, FE build provenance,
  ports, rollback switch.
- Per node: pull, `workflow-app update`, restart daemon/board, fresh boots.
- Exit: user-verified on a real node; legacy removal is a separate later
  decision after soak, not bundled into cutover.

## 5. Verification ladder

- Unit/contract: pytest for view-models, command services, BFF endpoints
  (success/refusal/DB-down), security middleware.
- FE: typecheck, build, generated-client drift check, component tests on
  slot editor + stepper with shared fixtures.
- System: existing selftest + eval 13/13 unchanged and green; MCP contract
  untouched (34 tools) — board work must not move the agent surface.
- Parity checklist: every legacy route/action mapped to its BFF equivalent
  or explicitly dropped with user ruling. No silent drops.
- Live: scratch DB + scratch HOME demo first (as with the v7.0.2 board
  demo), then one real node, then the rest. Push/tag/Release separate.

## 6. Risks and mitigations

| Risk | Mitigation |
|---|---|
| FastAPI/Pydantic install fails in contained env | Phase 0 spike gates everything; stdlib fallback keeps contract |
| FE build not reproducible / Node creep at runtime | Static build shipped; node never builds; pin toolchain versions |
| XSS via worker-written artifact markdown | Raw HTML disabled in FE renderer; contract test with hostile fixture |
| DNS rebinding / CSRF against localhost BFF | Host allowlist, Origin check, CSRF token, SameSite cookie, no CORS |
| BFF becomes second domain logic | Thin routes rule; writes only via shared services; review checklist |
| Dashboard payload / DB polling load | Split slices, measured poll interval, query-count tests |
| Settings endpoint leaks secrets | Redaction of env values; contract test asserts absence |
| Artifact path traversal | Server-side containment check inside registered area/repo |
| Version skew FE vs BFF across nodes | Same package/version; capabilities handshake; additive-only v1 |
| Cutover breaks operator's only UI | Legacy flag + one-version soak; rollback is a flag flip |

## 7. Ruled decisions (v1, 2026-12-25)

1. **Sequencing — Ruled:** board separation lands before the 7.1 track
   schema, as its own version step.
2. **FE build artefact path — Ruled:** package-time build from in-repo source;
   committed static build only if the tree-distribution install path requires
   it.
3. **Legacy SSR lifetime — Ruled:** retained for one soak version behind a
   flag; removal decided separately.
4. **BFF process supervision — Ruled:** boot starts daemon + BFF; `board`
   serves the BFF standalone for testing.
5. **Contract §7 items — Ruled:** adopt the six endpoint-contract rulings
   (idempotency store, SSE source, markdown rendering, dashboard slicing,
   trace laziness, `areas:add` timing) in endpoint-contract v1 §7.
