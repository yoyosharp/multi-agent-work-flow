# Parallel agents — portable workflow spec (parallel layer)

Companion to `control-plane-pm.md`. Applies when ≥2 workers may run concurrently or a worker can start outside the plane's session. Fill every `<…>` placeholder on adoption; delete paragraphs that don't apply — never silently weaken the token/kill/review rules.

## 1. Roles

- **Worker (PM)**: an AI coding-agent session (any harness) or a human operator, executing one phase of one task. Launched by the human on any terminal (cwd = the task's worktree, or the main checkout for read-only work); the plane spawns a terminal session only on the human's explicit order. Both are first-class executors.
- **Control plane**: registry + verifier — ratifies claims, curates TASK_LIST, polls durable artifacts, and verifies finished work; never executes phases. It need not be alive for a worker to launch, but no execution happens without its grant (§3).

## 2. Parallelism rule

Two workers may run concurrently iff **write domains are disjoint** (different worktrees/branches, or disjoint paths in a shared checkout) and **resource tokens are disjoint** (§4). Canonical split (proven): test worker in the worktree (owns `src/test/`, `TEST_` commits on the agent branch) ∥ manual-test worker on the main checkout (read-only tree, no git ops, no service restarts, insert-only fixtures, plain HTTP). The board is the task-dir artifacts: worklog.md = per-worker heartbeat, TASK_LIST.md = cross-task index.

## 3. Execution token

One token per **declared write domain** (normally one per task; §5 scope-split grants one per domain on the same task). Every GRANTED row in `<task-dir>/workers.md` holds its declared domain: only holders write/commit/build/boot there; everyone else — second worker, plane, human at another terminal — is read/review-only there.

- **DECLARE** (worker's first action): append a workers.md row — identity label/host:pid, launched-by (`human` | `control-plane`), phase, write domain, resource tokens needed, risk class (`low` / `medium` / `high` / `critical` — the risk of the phase's actions, not of the task). Status DECLARED. **host:pid is informational, not authoritative** — an agent session may be unable to capture its own agent-process pid (the shell it types into is not the agent); record the best available pid, never block on it.
- **Ratify**: plane-side, on boot or the next control-plane poll, checking §2 against active workers → GRANTED, or DENIED with reason. GRANT IS ATOMIC: execution token + all requested resource tokens together; before GRANTED: read-only prep only. Method-fit and the **risk gate** (high/critical claims wait for a released human confirmation) are part of ratification — full walk: [verify duties](verify-duties.md).
- **Heartbeat**: no dedicated file — worklog append, new commit, or write-domain mtime change. **Artifact signals are the authority**; a live process matching the claim's host:pid is a bonus signal only — with an unverifiable pid, artifacts alone decide staleness (an all-artifacts-cold row is STALE regardless of live same-name processes, and a fresh-artifact row is alive regardless of a dead recorded pid).
- **Long operation marker**: before a single operation expected to exceed `STALE_AFTER`, the worker appends `[LONG-RUN] START <operation>; checkpoint <UTC time>` to worklog; it appends `[LONG-RUN] DONE <operation>` at completion. A future checkpoint defers STALE marking until that time. If a challenger arrives meanwhile, the challenge window starts at the checkpoint, so an active operation is not revoked mid-run.
- **RELEASE**: worker writes report + `DONE` marker, flips its own row RELEASED; resource tokens return to the pool.
- **CLOSE**: plane-ratified — it verifies SHAs/report, appends the closing worklog entry, records the phase in TASK_LIST; ratification walk: [verify duties](verify-duties.md).

## 4. Resource tokens

Every shared mutable resource — service port, backing store, build lock — has a token; at most one holder. **One token per resource, not one global token.** The plane grants via the workers.md row. Shared-store caveat: a per-port token doesn't protect the DB behind it — concurrent workers on one store each declare a **fixture domain** (tables/rows touched) in manual-testing.md; the plane checks fixture-domain disjointness before the second grant. Unit tests / compile-only work need no token.

## 5. Occupied-task conflicts

On a conflict — a challenger vs an occupied or STALE row — read [conflicts](conflicts.md).

## 6. Executor substrate — harness-independent

Executors are bound only through on-disk artifacts and process behavior (§3 ledger, appends, commits, liveness) — never harness APIs. Any substrate that can read/write files, run builds, and be identified by host:pid qualifies.

- Workers are terminal sessions (any harness), human-launched, or plane-spawned only on the human's explicit order; they outlive the plane session; human-launched sessions are trusted by the human directly. Spawn rules, the plane-spawn **probe gate**, and environment respect (inherited model/provider config — never overrides; permission allowlist; no settings mutation) live in the `spawn-worker` skill — single home, loaded at the spawn moment.
- Typing into a live worker's terminal is fine; substantive decisions landing that way are mirrored by the worker into worklog/qa.md — artifacts are the single source of truth, terminals disposable. A human may execute a phase as a worker under the same rules (identity column records who/what runs it).

## 7. Poll-driven recovery

The plane runs one fixed cycle per watcher poll (cycle inventory and poll mechanics: [async inputs](async-inputs.md)). A fresh GRANTED claim is adopted as-is; a newly observed DECLARED claim is ratified on that poll. A stale claim enters §5's challenge ladder only when an admissible claimant needs the domain. Inbox rows are delivered on the worker's next poll; no live message channel is required — poll/inbox rules: [async inputs](async-inputs.md). PAUSE ALL stops plane-owned workers only; human-launched workers keep their GRANTED claims and continue.

Ledger write ownership: workers.md rows are exempt from declared write domains — every participant writes its own row and status flips; curation of *other* rows stays plane-only. Appends win over inline edits; no locks.

## 8. Control-plane singleton

At most one live plane (two ratifiers can race grants); lock refresh, `LOCK_STALE` takeover review, and stale-lock escalation are plane duties — [core spec](control-plane-pm.md) (Plane liveness). Workers never take over a lock or boot a second plane — surface a stale or unverifiable lock to the human.

## Constants (tune per adoption)

`HOT_RATE`=3 min (poll while anything is moving) · `WATCH_RATE`=10 min (markers present, nothing changed) · `IDLE_CAP`=30 min (no markers, long empty streak) · `BACKOFF_AFTER`=3 (empty-diff streak that starts backing off) · `STALE_AFTER`=30 min (cold artifacts before marking STALE; a future LONG-RUN checkpoint defers it) · `CHALLENGE_WINDOW`=20 min (recovery window after a real contender appears; active long-run checkpoint extends it) · `LOCK_STALE`=2·IDLE_CAP=60 min (plane lock age before takeover review — a backed-off plane legitimately presents a lock up to IDLE_CAP old) · `RELAY_STALE`=30 min (relay scan interval/age threshold). Poll cadence is laddered by the fixed scripts (see `_bin/README.md`): a session re-registers its wake when its tick prints `POLL-RATE x → y`, and any changed diff snaps the rate straight back to `HOT_RATE`. Staleness thresholds are wall-clock and decoupled from poll cadence. Env overrides: `BACKOFF_AFTER`, `HOT_RATE`, `WATCH_RATE`, `IDLE_CAP`, `LOCK_STALE`.

Slug charset: task-dir slugs and worktree names use `[a-z0-9-]` (hyphens) — underscores in dir names collide with the `.` separator convention and break slug parsing in logs/indexes.
