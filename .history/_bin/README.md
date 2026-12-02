# _bin — fixed workflow scripts (one per platform)

Fixed, pre-allowlisted probe/action scripts for the control plane and
workers. Prefer one exact script invocation over composed shell commands,
which can drift into permission prompts. Same inventory per platform:

| Script | Purpose | Writes? |
|---|---|---|
| `tick` | Change probe: task artifacts, claim rows, worklog tail, worktree state. `--diff` emits changed sections only; unchanged = no output. Emits `POLL-RATE x → y` on cadence transitions. | private snapshots |
| `clock` | Situational push-wake protocol (v6.5): the same 3-min cycle as `watcher` (diff probe + worker wakes + overdue check + board regen), installed only where a push wake is supported (a working `codex queue` CLI). The wake has two delivery forms: **push** (`codex queue`, Codex-only, in-process nudge) and **pull** (the always-written `.history/_runner-notices.md`, read on activation — the fallback when no push wake exists; on Claude the `wake-gate` hook gates scheduled wakeups against it). The general mechanism is `watcher` (see `async-inputs.md` §1), which this does NOT replace. Linux/macOS + Windows (`clock.ps1` via Task Scheduler). | `.history/._runner_state`, `.history/_runner.log` |
| `watcher` | General polling (v6.6): one cycle every 3 min — the always-installed clock on every platform and harness. Runs `tick --plane --diff`; on a non-empty diff appends a notice to `.history/_runner-notices.md`, attempts the harness wake (`codex queue`), and regenerates the board. Also worker inbox-change wakes, the overdue check, and time-gated stale/relay scans. See `async-inputs.md` §1. | `.history/._poll_state`, `.history/_poll.log`, `.history/_runner-notices.md` |
| `claim-rows` | Shared claim-row parser (v6.5): `claim_rows <workers.md>` → TSV `num<TAB>worker<TAB>phase<TAB>status<TAB>risk` (both header shapes, old shape included); `close_text <worklog.md>` → the last CLOSE block. Sourced by board, tick, status, stale, chain, closecheck, shutdown, selftest. Windows: `claim-rows.ps1`. | no |
| `wake` | Shared harness wake helper (v6.6.5, Linux/macOS): `harness_wake <role> <slug> <message>` — `codex queue` on Codex, notice fallback otherwise (no other push wake). Sourced by clock.sh, watcher.sh and shutdown.sh. | no |
| `notices` | Durable notice-file helper (v6.6): `notice_add <role> <kind> <summary> [content]` appends to `.history/_runner-notices.md` (UTC-timestamped, content capped at 80 lines); dot-sourced by `watcher.sh`/`clock.sh`/`shutdown.sh`, never removes a notice. | `.history/_runner-notices.md` |
| `chain` | Hash-chained evidence log (v6): `chain.sh append <slug>` chains a CLOSE entry, `chain.sh verify <slug>` checks the chain; `closecheck.sh anchors` verifies it at CLOSE. Windows: `chain.ps1` (untested). | task worklog `chain: <hash>` lines |
| `merge-index` | API index merge (v6): `merge-index.sh <rows-file>` merges a worker's task-dir rows into `.history/_shared/api-index.md` — newest `last-verified-by` wins per `METHOD + path`, origin `discovered-by` kept. Refuses rows carrying secret values (bearer/JWT/password/api-key/token). Run by the plane at CLOSE (ratify). Windows: `merge-index.ps1` (untested). | shared index |
| `server` | Blessed server lifecycle (v6): `server.sh <slug> start\|stop\|status` boots/stops the manual-test app server from `MT_BOOT_CMD` in `api-config.env` and records a pidfile; `stop` takes no pid argument and verifies the live pid (cmdline marker `MT_SERVER_MATCH` + worktree cwd + task port) before killing just that pid. Raw `kill`/`pkill`/`killall` is hook-blocked. Windows: `server.ps1`, exercised by the native `run-server-matrix.ps1` probe; it verifies cmdline marker + listening port, but has no worktree-cwd check and no native kill-hook. | task pidfile `server.pid` |
| `declare-role` | Declare this session's workflow role to the hook registry (v6.3): `declare-role.sh <role> [slug] [label]` writes `.history/_sessions/<agent-pid>` (`role=`, and for worker `slug=`); the hook reads the registry first, then the env var, then cwd. A short slug resolves to its unique full slug at DECLARE (no match or ambiguous → refused). No env var or cd needed — the command declares the role itself. Windows: `declare-role.ps1` (session-id fallback when the pid walk fails in the Codex sandbox — core-spec item 12). | the session's own registry file |
| `boot` | One-call plane boot (v6.3.1): declares plane, clears spent shutdown markers, takes `plane.lock` (a live or unverifiable lock REFUSES — never takes over), registers the watcher (+ situational clock) jobs, records `._plane_session`, prints ONE sweep summary. | `.history/._plane_session`, role registry, `plane.lock` |
| `eval` | 47-scenario eval suite (v6, tracks D + E + F + G + H): installs the package fresh in a temp project and checks init, selftest, scaffold, tick, anchors, ratify, risk, chain, clock, Stop hook, templates, domain guard, line cap, metrics row, API index (miss/hit/stale/merge-conflict/cross-machine/migration), server lifecycle (start/test/stop, forged pidfile, server left running at CLOSE), board categories (kinds, chips, counts), auto-refresh tag, clock board regen, board v2 (gates inbox, fleet matrix, task page), lock holder parsing (malformed lock, stale takeover). Windows: `eval.ps1` (same 47 scenarios; hook scenarios skip — no bash hook on Windows; server scenarios skip when no python is on PATH; the 16b leak check is linux-only). | stdout `EVAL-PASS` / `EVAL-FAIL` |
| `tokens` | Session token-usage report from harness transcripts: `sessions <id>…` / `day <YYYY-MM-DD>` / `list` (raw in/cacheR/cacheW/out, fresh = their sum; dedup by msg id). | no |
| `lock` | plane.lock take/status/heartbeat/release; holder parsed from the `^host:pid` line only (v6 track H — the old whole-file regex read the timestamp as the holder); Windows take formats host:pid with `-f` (no adjacent-variable interpolation). Mac: holder liveness via `lsof -p` (cwd check); Windows: live-pid + age only, no cwd binding (disclosed gap). Heartbeat: `lock.sh heartbeat` (Linux/macOS; `lock.ps1 heartbeat` on Windows). Windows: `lock.ps1`. | plane.lock only |
| `shutdown` | One-call, fire-and-forget control-plane shutdown (v6.3.1): role check (declared `plane` or plane.lock holder is a live agent process), broadcast (`.history/SHUTDOWN.md` + one SHUTDOWN inbox row per task with a live claim, harness/pane nudges), stops managed servers via `server.sh stop` only (an unverifiable server is reported, never raw-killed), uninstalls the clock job, writes `.history/._watcher_stop`, releases `plane.lock`, prints still-live claims (the human closes/kills them; no end-state verification — user ruling 2026-11-19). Windows: `shutdown.ps1` (v6.6.2) — harness wake instead of pane nudges, uninstalls the watcher job as well as the clock job. | `.history/SHUTDOWN.md`, inbox rows, `._watcher_stop` |
| `status` | board: TASK_LIST, claim rows, signal freshness, worktrees | no |
| `board` | Human UI tracker (v6.4 Board v2): one-shot writes `.history/board.html` + per-task pages `.history/board/<slug>.html`; `board.sh serve [port]` = localhost:8791, reload = regenerate, and serve mode enables the gate forms. Overview: pulse tiles, gates-only inbox (open Q/F A-slots, BLOCKED clearer:human, plan/final-review/delivery gates — running/finished work never appears), fleet matrix (tasks × 14 phases), live tasks with mini-steppers + filter chips, plane messages demoted to a collapsed Activity feed. Task page: goal/risk/branches, 14-step stepper (gate nodes distinct, manual-test waived shown grey), delivery-prerequisites checklist (derived, never stored), docs tabs rendered by a small vendored JS markdown renderer (one delimited, swappable block; source toggle + IDE deep link), Compact/All/Raw worklog trace. WRITE RULE: forms write ONLY on an explicit Submit press — typing is a local draft, no autosave; one Submit writes the batch; a Submit is fill+release in one step (A-slot filled + status row → RELEASED), guarded by the rendered file's sha256 (stale → 409, no write); POST /relay appends one canonical inbox row (PLAN-APPROVED / WAIVE / FINAL-REVIEW-CONFIRMED / DELIVERY-APPROVED). Static mode renders the same gates read-only. Plane messages carry `kind:<question\|decision\|blocker\|status\|handoff>` (track G; no marker → uncategorized, never dropped), filter chips in the Activity feed. Auto-refresh every 180 s (`BOARD_REFRESH_SECS`, 0 disables) with scroll restore; the clock regenerates the static files after a non-empty diff (board.html + board/ are outside tick's diff). Linux/macOS (`board.sh`) + Windows (`board.ps1`, HttpListener serve on 127.0.0.1, no Python). | `.history/board.html`, `.history/board/*.html`; serve-mode Submit: the task's qa.md/review.md/plan.md A-slots + status rows, inbox.md relay rows, worklog trace lines |
| `relays` | ANSWERED qa rows, open review findings, open passes, stale inboxes | no |
| `stale` | per-claim staleness ladder (worklog age, commits, domain writes) | no |
| `closecheck` | CLOSE inputs: branch commits, clean tree, reports, DONE, SHAs. `closecheck.sh anchors <slug>` (`.ps1 -Anchors`) runs the v5 anchor gate over the last CLOSE entry — active by default in this package. | no |
| `delivery` | pre-flight: commits on agent branch, non-TEST_ cherry-pick list, verdict | no |
| `scaffold` | seed task dir from templates (workers.md/qa.md/worklog.md/inbox.md/plan.md; idempotent, never overwrites) | task dir files |
| `init` | Project-level init for v6: pre-install floor check, dirs/per-component gitignore/pointer block/TASK_LIST/api-config, API index seed (`.history/_shared/api-index.md`), `.claude` (mapped from package `.workflow-agent/`) symlinks into worktrees; idempotent, receipted (`.history/_init_receipt.md`). `--check-only` runs the floor check with no writes (and previews the gitignore/index changes). Migrates the old blanket `.history/` ignore on re-run. See `ADOPT.md` §3 for the init contract. | receipt file |
| `api` | Manual-test driver: project auth scaffold from `api-config.env`, request logging to the task evidence file | task evidence file |
| `evidence` | Evidence appender for calls made outside `api`: `evidence.sh <slug> log '<heading>' '<req-body>' ['<session>']` with the raw response on stdin; `note`/`show` subcommands | task evidence file |
| `selftest` | Gate self-test: builds throwaway fixtures, proves every mechanical gate can fail AND pass (anchor gate per-anchor, ledger parsers per generation). `SELFTEST-PASS` or exit 1. Run it after any gate change and before adopting a package update. | throwaway `_selftest/` dir (cleaned) |

`api.sh`, `evidence.sh` and `server.sh` read `.history/_bin/api-config.env` — see `ADOPT.md` §3 step 6 for the conditional fill (only if the project uses `api.sh`). Without it, `api.sh` and `server.sh`
refuse with instructions instead of guessing. The scripts themselves are
project-neutral: auth-flow/base/envelope changes go in the config, never in
the scripts — the script paths stay allowlisted while the project adaptation
lives in one gitignored file.

## Polling and notifications

Register a durable wake for the plane's watcher (`watcher`, every 3 min — the
general mechanism) and each worker's `tick`. Where a push wake is supported,
also register the `clock` (same cycle, situational). One fixed invocation
handles each role. Inbox rows and claim changes arrive on the next poll; no
live-session message channel is required. `tick -Plane` refreshes `plane.lock`
only while a live plane session holds it (a scheduled cycle never
refreshes). Its diff portion is silent when unchanged; due time-based scans
print their findings. The poll-rate ladder below governs the worker's own wake
cadence (see [constants](../docs/workflow/parallel-agents.md)).

**Poll-rate ladder.** Polls run at `HOT_RATE` while diffs change; after
`BACKOFF_AFTER` consecutive empty polls, cadence backs off to `WATCH_RATE`
when task markers exist (non-terminal claim rows, ANSWERED qa rows,
unresolved review findings) and to `IDLE_CAP` otherwise. A transition prints
`POLL-RATE <old> → <new> min (streak N)` — the owning session re-registers its
wake at the new cadence (delete + recreate, same prompt). Any changed diff
resets the streak and snaps the rate straight back to `HOT_RATE`; backing off
never delays noticing work. Streak state lives beside the snapshots
(`.<slug>.streak`, `.<slug>.rate`; separate plane/worker namespaces, so a
plane probe cannot consume a worker's change signal). Staleness thresholds
(`STALE_AFTER`, `RELAY_STALE`, `LOCK_STALE`) are wall-clock and decoupled from
poll cadence; values live in the [constants](../docs/workflow/parallel-agents.md),
not here. Env overrides: `BACKOFF_AFTER`, `HOT_RATE`, `WATCH_RATE`,
`IDLE_CAP`, `LOCK_STALE`.

The diff probe cannot detect elapsed time. The watcher runs `stale` and `relays`
when due (each `STALE_AFTER` / `RELAY_STALE` apart). Use `watcher.sh --stale-now` (or
`clock.sh --stale-now` where the clock is installed) before a conflicting
grant. Scans are read-only; the plane verifies candidates before changing
claim or relay state. Scan intervals can be tuned with `STALE_SCAN_EVERY` and
`RELAY_SCAN_EVERY` (seconds).

## Platforms and allowlisting

- **linux/** — bash, GNU stat/find. Reference implementation.
- **mac/** — bash, BSD `stat -f`, no `/proc` (lock holder check via `lsof -p`).
- **windows/** — PowerShell 5+. Run: `powershell -File .history\_bin\windows\<script>.ps1`.

Allowlist exact script paths (no wildcards). On Windows allowlist the
`powershell -File` invocation. Scripts live under `.history/`, which is
per-component gitignored (only `_shared/api-index.md` is shared); copy
package updates deliberately to adopted installs.

**A check that has never failed has not been shown to work.** Any change
that adds or edits a mechanical gate (a closecheck anchor scan, a parser, a
ladder signal, the API-index merge rule, a gitignore shape) lands in the same
change as its proof-it-fails fixture in
`selftest` — run `selftest.sh` / `selftest.ps1` and paste the verdict into
the worklog. A gate edit whose selftest case is missing reverts.
