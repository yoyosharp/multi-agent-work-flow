# Board BFF endpoint contract — draft

Status: **DRAFT** (2026-12-21). Ruled inputs: per-node FastAPI + React BFF,
central DB only, no central application server, each node runs on its host
resources (v7.1 plan §0/§8). Endpoint shapes, DTO fields, and defaults below
are proposals until the user rules. Nothing built.

## 1. Principles

- **Screen-shaped, not CRUD.** Reads return the view-model a screen needs;
  writes are named commands (`slots:submit`, `node/pause`). No generic
  `PATCH /tasks/{id}`, no claim/transition/grant endpoints, no raw state edit.
- **BFF is an adapter.** FastAPI/Pydantic live only in the BFF. Routes parse a
  DTO, call a framework-free application service, map result/refusal to a
  response. Invariants stay in the shared services used by MCP/CLI/board.
- **This node only for local actions.** Spawn, guard install, MCP
  registration, helper bind, and node pause act on the node serving the BFF.
  The request never carries a target `node_id` for these; the server derives
  it from its own node identity. Cross-node data is display-only.
- **Fail closed.** DB unreachable → `503 db_unavailable`, no cached state,
  no queued writes. This preserves the v7 app-down rule.
- **Human Submit semantics preserved.** Typing is a local FE draft; one
  explicit Submit writes and releases the batch. No autosave, no inferred
  release. Human slot fill is never refused by decisiveness policy.
- **Area-ready.** DTOs carry `area_id`/`area_type` and task `tracks[]` from
  the start, so the 7.1 multi-track board does not need a contract break.
  Before the track schema lands, the BFF synthesises one implicit track.

## 2. Transport conventions

- Base path: `/api/board/v1`. FE static build served same-origin by the BFF.
- JSON only for API calls. Timestamps are epoch seconds (DB convention);
  the FE formats in local time. `server_time` (epoch) rides on bootstrap.
- IDs: `task_id`, `project_id`, `node_id`, `area_id` are strings;
  `decision_id`, `artifact_id`, `qa_id`, `review_id` are integers.
- Pagination: `page` (≥1), `per_page` (default 25, max 100). List responses
  carry `items`, `page`, `per_page`, `total`.
- Unknown enum values from a newer DB must render as-is in the FE, not crash.
- Additive fields are compatible; removing/renaming a field or changing a
  command's meaning requires `/v2`.

### Errors

One error shape everywhere:

```json
{
  "error": {
    "code": "stale_slot",
    "message": "Q3 changed since this screen loaded.",
    "details": { "slot_ref": "Q3" },
    "request_id": "bff-01J..."
  }
}
```

| HTTP | code | Meaning |
|---|---|---|
| 400 | `bad_request` | Malformed JSON / unsupported content type |
| 403 | `csrf_failed` / `origin_refused` / `host_refused` | Same-origin checks failed |
| 404 | `not_found` | Task/project/artifact/decision does not exist |
| 409 | `refused` | Domain refusal (paused node, live claim, duplicate spawn, already registered) — `message` carries the service's reason |
| 409 | `stale_slot` | A slot changed since the screen loaded; FE shows current vs draft and asks for explicit re-submit |
| 409 | `node_not_registered` | No node_id on this node; run install first |
| 422 | `validation_error` | DTO validation failed; `details.fields[]` names each field |
| 503 | `db_unavailable` | Central DB unreachable; fail closed, nothing recorded |

Domain refusals keep the service's exact reason text — the board never
invents a friendlier paraphrase that hides the rule that fired.

### Security (localhost is not a free pass)

- Bind `127.0.0.1` only. No CORS. `Host` header allowlist
  (`127.0.0.1`, `localhost`, configured port) against DNS rebinding.
- Command endpoints require a CSRF token: BFF sets a `SameSite=Strict`
  cookie at bootstrap; FE echoes it in `X-Board-CSRF`. `Origin`, when
  present, must be same-origin.
- Actor is server-set to `human`; the client can never supply an actor,
  role, or node identity.
- Request body size cap (default 256 KiB); artifact content is a separate
  read with its own cap.
- Settings responses redact env values from registered MCP entries; paths
  and command lines may show (localhost operator surface), secrets may not.
- Artifact markdown is returned raw; the FE renderer must not render raw
  HTML from artifact bodies (XSS via a worker-written artifact is a real
  path). Sanitise or render with raw HTML disabled.

### Idempotency and concurrency

- Command endpoints accept `Idempotency-Key` (FE generates one per Submit
  intent, reuses it on retry). Default: BFF keeps a short in-memory dedupe
  window (10 min) plus domain state checks (already-released decision,
  live claim, already-paused node) make replays safe. A persistent
  idempotency table is an open decision (§7).
- Slot submit carries `base_updated_at` per slot. If a slot changed since
  load, the whole batch is refused `409 stale_slot` with current values —
  never a partial silent overwrite. This is a concurrency guard, not a
  decisiveness refusal: explicit re-submit after seeing the diff succeeds.

## 3. Read endpoints

### `GET /bootstrap`

First call the FE makes. Node identity, versions, capabilities, CSRF seed.

```json
{
  "server_time": 1766300000,
  "node": { "node_id": "…", "registered": true, "paused": false },
  "versions": { "app": "7.0.5", "db": "7.0.5", "mismatch": false },
  "capabilities": { "tracks": false, "shared_artifacts": false, "sse": true },
  "csrf_token": "…"
}
```

`capabilities` lets one FE build serve pre-7.1 and 7.1 nodes during rollout.

### `GET /dashboard`

The five-second screen: status strip, node pause state, migration warnings,
pending-gate count, living workers. Task list and summary stay separate so
sections refresh independently.

```json
{
  "strip": { "plane_online": true, "living_workers": 2,
             "pending_gates": 1, "needs_review": 3 },
  "node_pause": { "paused": false, "clean": false,
                  "counts": { "working": 2, "held": 0, "stale": 1 },
                  "agents": [ { "agent_id": "…", "role": "worker",
                                "task_id": "…", "state": "working",
                                "last_heartbeat": 1766299900,
                                "held_at": null } ] },
  "warnings": [ { "kind": "form_migration", "message": "…" } ],
  "living_workers": [ { "agent_id": "…", "task_id": "…",
                        "area_id": null, "last_heartbeat": 1766299900 } ]
}
```

### `GET /tasks`

Query: repeatable `status` (absent = default set excluding DELIVERED/CANCEL;
`status=NONE` = explicit empty set, preserving today's URL contract),
`form_id`, `project_id`, `area_type`, `q`, `page`, `per_page`.
Ordered `last_action_at` desc, parked tasks sink — as today.

Response: `items[]`, `counts` per status (same non-status filters applied,
so chips and footer agree), `facets` (`forms[]`, `projects[]`, `area_types[]`
from actual values), pagination fields.

Task list item:

```json
{
  "task_id": "…", "project_id": "…", "goal": "…",
  "status": "IN_PROGRESS", "last_action_at": 1766299000,
  "tracks": [ { "area_id": "…", "area_type": "backend",
                "form_id": "feature", "form_version": 1,
                "phase": "impl", "status": "IN_PROGRESS",
                "phases": ["charter", "design", "impl", "review", "done"],
                "worker": { "agent_id": "…", "node_id": "…", "live": true } } ],
  "pending_gates": 0, "open_slots": 2
}
```

### `GET /tasks/{task_id}`

Full detail view-model: task header, per-track phase sequence (completed /
current / upcoming / gate markers / claim), artifacts grouped by area
(metadata only), human slots grouped by area, workers, and action
affordances the FE may offer (`can_park`, `can_resume`, `can_spawn[]` with
refusal reasons when not). Viewing a parked task is not a touch.

Slot shape (Qn/Fn/Dn unified):

```json
{
  "slot_type": "Q", "slot_ref": "Q3", "slot_id": 41,
  "area_id": "…", "phase": "design", "status": "OPEN",
  "prompt": "…", "value": "", "updated_at": 1766298000
}
```

Fn slots add `review_id` + `finding_ref`; Dn slots add `gate`.

### `GET /tasks/{task_id}/artifacts/{artifact_id}/content`

Lazy modal load. Returns `{ artifact_id, name, kind, area_id, phase,
content_ref, markdown }`. If the body lives on another node and shared
storage is not yet available: `409 refused` with reason
`artifact body is on node …` — never a silent empty modal. Path traversal
outside the registered area/repo is refused server-side.

### `GET /tasks/{task_id}/trace?cursor=&limit=`

Collapsed-by-default audit/worklog trace, cursor-paginated, newest first.
Kept out of the detail payload so detail stays light.

### `GET /gates/pending`

HELD decisions grouped by task, area named on each gate:
`decision_id, task_id, project_id, area_id, area_type, gate, verdict,
decided_by, expires_at, created_at`.

### `GET /summary?days=7|14|30|all` and `GET /summary.csv?days=…`

KPI strip, status distribution, created-vs-delivered trend, token panel,
project health — the current Summary section as data. CSV keeps today's
export shape.

### `GET /ledger?task_id=&resolver=&limit=50`

Decisiveness ledger rows + adopted/escalated/overridden counts over the
shown rows, as today.

### `GET /control-summary`

Composed control-plane summary entries (purpose, blocker, next action,
acceptance, report link) for open tasks. The app composes; it does not judge.

### `GET /status`

App/DB health: DB reachable, app vs DB version, node registration, paused
nodes, queue/notice counts. This is the operator's mismatch surface when
the MCP version gate refuses a node.

### `GET /projects`

Registered projects with areas: per-area location on this node (path,
harness, guard/hook installed), `on_this_node: false` when absent,
task/track counts by status, pending gates, last activity, workflow version.

### `GET /projects/registration-options`

Area types from the registry, harnesses (`claude`, `codex`), this node's
registration state. Drives the Register form without hardcoding in the FE.

### `GET /settings`

General info (versions, node, DB target with credentials redacted) plus MCP
registration panel: per harness — detected, registered, registered entry
(redacted). Guard/hook state lives on `/projects`, per area.

### `GET /helpers`

Helper bindings: pid, harness, project, bound_by, live/dead. Human-only
surface; the FE shows it under Projects as today.

## 4. Command endpoints

All commands: JSON body, CSRF header, `Idempotency-Key` accepted, actor
`human`, audit recorded by the service layer. Success returns the smallest
useful result plus the refreshed slice the FE needs (no full reload).

| Endpoint | Body | Success | Notes |
|---|---|---|---|
| `POST /tasks/{id}/slots:submit` | `{ answers: [{ slot_type, slot_id, finding_ref?, value, base_updated_at }] }` | `{ applied: [...], skipped: [...], task_status }` | One transaction; Qn answer + RELEASED inbox notice; Fn DEFER → waiver decision; Dn change → new fill+release; parked task resumes; ledger recorded |
| `POST /gates:fill-release` | `{ task_id, area_id?, gate, verdict, decided_by?, expires_at? }` | `{ decision_id, status: "RELEASED" }` | Today's gate Submit (fill + release in one step) |
| `POST /gates/{decision_id}/release` | `{}` | `{ decision_id, status }` | Release a HELD decision |
| `POST /tasks/{id}/park` | `{}` | `{ task_id, status: "ON_STALE" }` | Refused while a claim is live, as today |
| `POST /tasks/{id}/resume` | `{}` | `{ task_id, status }` | Touch restores phase-derived status |
| `POST /tasks/{id}/spawn` | `{ area_id?, phase }` | `{ task_id, area_id, phase, notice_id }` | This node only; refused when paused, live worker owns the (task, area), or phase not claimable |
| `POST /node/pause` | `{}` | node pause state (as `/dashboard`) | This node only; human action never refused by pause itself |
| `POST /node/resume` | `{}` | node pause state | Clears flag + held |
| `POST /projects:register` | `{ project_id, name?, areas: [{ area_type, path, harness }] }` | `{ project_id, areas: [...] }` | Same init logic as CLI; pre-7.1 maps to one backend area; already-registered-on-this-node refused |
| `POST /projects/{id}/areas:add` | `{ area_type, path, harness }` | `{ project_id, area }` | 7.1; same registration path for the new area only |
| `POST /projects/{id}/guard:install` | `{ area_id, harness }` | `{ installed: [...] }` | Project/area-scoped only, never global; repo must exist on this node |
| `POST /settings/mcp:register` | `{ harness }` | `{ harness, note }` | Global harness config; touches no project |
| `POST /helpers:bind` | `{ pid, harness, project_id }` | `{ agent_id, pid, project_id }` | Human-declarable only; pid + process start identity |
| `POST /helpers:unbind` | `{ pid, harness? }` | `{ unbound: n }` | Session falls back to plane default |

Explicitly **not** endpoints: claim, transition, grant, ratify, create_task,
edit state, delete task, override/skip gate. Those stay plane/human-order
paths outside the board, exactly as the MCP tool ban list already rules.

## 5. Live updates (SSE)

`GET /events` — `text/event-stream`, same-origin, CSRF not required (read),
heartbeat comment every 25 s.

```text
event: board.invalidate
data: {"scopes":["dashboard","task:T-123","gates"],"reason":"slot_answered","at":1766300000}
```

- Events are invalidation hints only; the FE refetches the named slice.
  No state is pushed, so a missed event costs one poll cycle, not correctness.
- Source, first cut: BFF polls the DB on a short interval (default 3 s)
  comparing cheap change markers (max `updated_at` per scope, HELD count,
  pause flags) and emits diffs. No `LISTEN/NOTIFY` dependency yet; adding
  it later changes the source, not the contract.
- FE fallback: if SSE drops, poll the visible slice every 15 s and show a
  quiet "reconnecting" state. DB-down surfaces as the fail-closed banner,
  not stale data.

## 6. Contract discipline

- Pydantic DTOs are the source; OpenAPI is generated; the TypeScript client
  is generated from OpenAPI and committed. CI/build fails if the committed
  client drifts from the generated one.
- Contract tests per endpoint: success shape, refusal shape, DB-down shape.
  Fixtures shared with FE component tests.
- The FE never constructs URLs by string concatenation outside the
  generated client.

## 7. Open decisions (defaults proposed — user rules)

1. Persistent idempotency table vs in-memory window + domain checks.
   *(Proposed: in-memory first; domain checks already make replays safe.)*
2. SSE source: BFF DB poll (3 s) vs Postgres `LISTEN/NOTIFY` now.
   *(Proposed: poll first; notify when poll cost is measured, not guessed.)*
3. Artifact markdown: raw + FE renderer with raw HTML disabled, vs
   BFF-sanitised HTML. *(Proposed: raw + FE renderer, one renderer to audit.)*
4. Dashboard as split slices (`/dashboard`, `/tasks`, `/summary`, …) vs one
   aggregate payload. *(Proposed: split; sections refresh independently.)*
5. Trace/audit in task detail payload vs lazy `/trace`.
   *(Proposed: lazy.)*
6. `areas:add` in the first BFF cut or with the 7.1 track schema.
   *(Proposed: with track schema; contract reserves the shape now.)*
