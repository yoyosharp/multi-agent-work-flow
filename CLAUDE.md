# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repository is

This is the **source package for a harness-agnostic multi-agent workflow template** ("control-plane / parallel-agents", v6.6.8) — not a runnable application. There is no build system, package manifest, or conventional unit-test suite. The product is a package of markdown specs, shell/PowerShell scripts, and agent config (Claude Code + Codex) that gets **adopted into other projects** per `ADOPT.md` (adoption/migration guide) and `README.md` (layout + install steps).

The workflow coordinates multiple AI-agent sessions on one codebase: a **control plane** (registry + verifier, never edits task code) dispatches and ratifies **worker** sessions (one phase per task), plus a **scoper** (`/grill`, pre-intake) and a **helper** (fixes the workflow install itself). Two harnesses: Claude Code (package `.workflow-agent/` maps to live `.claude/`) and Codex (`.workflow-agent/` → `.agent/`, `.workflow-agents/` → `.agents/`, `.workflow-codex/` → `.codex/`; `AGENTS.md.template` → `AGENTS.md` entrypoint).

This checkout is a **zip download (no `.git`)** of the package source. The `.workflow/` pristine-nested-clone model in `ADOPT.md` §0 applies to adopted installs, where this whole folder is the template being copied from (ADOPT.md §3 step 3a).

## Big-picture architecture (requires several files to see)

- **Binding = behavioral anchors, not document text.** `docs/workflow/anchors.md` is the one page every role reads IN FULL before anything else at boot. It defines the B1–B6 evidence anchors (gate output tail, labeled claims, handoff block, boundary routing, root-cause line, charter boundary) and the authority order: **anchors > toolkit (`.history/_bin/`) > project facts > charter**. Skills/plans are guidance, not law; what binds at CLOSE is anchor evidence, checked mechanically.
- **The 7-layer model** (`docs/workflow/dev/layers.md`): Core (phase sequence + gates), Implementation (role procedures + toolkit), Memory (record schemas + write-ownership, all durable state on disk under `.history/`), Enforcement (domain-guard hook + gates + selftest), I/O (board/status/relays), Bootstrap (adopt/migrate/init), Auditability (metrics/eval/tokens).
- **The toolkit is the only sanctioned means for repeated actions.** `.history/_bin/{linux,mac,windows}/` ships the same inventory per platform (tick, watcher, clock, boot, shutdown, server, declare-role, closecheck, delivery, scaffold, init, status, stale, relays, chain, lock, board, eval, selftest, …). One exact allowlisted invocation per script; re-composed shell that prompts repeatedly means a missing tool — surface it, don't re-compose. Full purpose table: `.history/_bin/README.md`. Windows = PowerShell 5+ (`powershell -File .history\_bin\windows\<script>.ps1`).
- **The domain-guard PreToolUse hook enforces role write-boundaries before each tool call.** `.workflow-agent/hooks/domain-guard.sh` (wired in `.workflow-agent/settings.json`; PowerShell port + `.workflow-codex/hooks.json` for Codex) derives a session's role from the `declare-role` registry (`.history/_sessions/<pid>` or `session-<id>`) → `WORKFLOW_ROLE` env → cwd. Plane writes only `.history/`; worker only its worktree + task dir; scoper only `.history/_pending/`; helper only its allowlist; secrets and destructive shell (including raw `kill`) blocked for every role.
- **`.workflow-agents/` is generated, never hand-edited** — produced from `.workflow-agent/` (single source) by the Codex scaffold step (ADOPT.md §3 step 6). The selftest drift gate proves byte-identity; if it fails, re-run the generation.

## Verification commands (run from the repo root)

```sh
# Gate self-test — after ANY gate change and before adopting a package update. Must print SELFTEST-PASS.
bash .history/_bin/linux/selftest.sh

# Fresh-install eval suite (temp project, needs git + python3 + curl). EVAL-PASS = 93/93 checks across 49 scenarios.
bash .history/_bin/linux/eval.sh

# Native Windows server-lifecycle probe (no WSL/Python/curl). Requires PowerShell 5+.
powershell -NoProfile -ExecutionPolicy Bypass -File .\run-server-matrix.ps1
# Linux/mac twin: ./run-server-matrix.sh — PROBE-PASS per test, any failure aborts.

# Change probe (second run with no changes prints nothing) and status table.
bash .history/_bin/linux/tick.sh --diff
bash .history/_bin/linux/status.sh

# Floor check (read-only) then init (idempotent, receipted .history/_init_receipt.md).
bash .history/_bin/linux/init.sh --check-only
```

There is no build/lint. Windows PowerShell scripts run via `powershell -File`; `.sh` under `linux/`/`mac/`.

## Rules that bind edits to this repo

- **100-line cap** on every agent-facing instruction file; detailed duties branch into linked sub-files (`verify-duties.md`, `worker-close.md`). A selftest line-count check enforces it.
- **A gate that cannot be shown to fail is a broken gate.** Any change adding/editing a mechanical gate (closecheck anchor scan, parser, ladder signal, API-index merge rule) lands in the same change as its proof-it-fails fixture in `selftest`; run selftest and paste the verdict into the worklog. A gate edit without its selftest case reverts.
- **One normative home per rule**; join-point copies cite the rule by ID, never restate it. `docs/workflow/dev/core-spec.md` is the minimal binding spec; `keys.md` is the frozen key vocabulary.
- **PowerShell files must be UTF-8 with BOM** (PowerShell 5.1 decodes BOM-less as ANSI and fails to parse). `init.ps1`/`selftest.ps1` gate this.
- **Slug charset `[a-z0-9-]`** (hyphens only); underscores collide with `.` separators in slug parsing.
- `dump/deleted-in-v6.6*/` and `.history/` runtime writes are machine-local; never hand-edit `.workflow-agents/` (generated) or adopted installs' files from here.

## Environment gotchas in this checkout

- **Hook scripts arrive without exec bits** (zip download). `selftest` fails ("wake-gate.sh is missing/not executable") until you run `chmod +x .workflow-agent/hooks/*.sh`.
- **`overdue_since_age` octal bug (known, unfixed):** `clock.sh:161` and `watcher.sh:129` compute `now_sod=$(( $(date +%H) * 3600 + … ))` without the `10#` guard used for `then_sod`. When local hour, minute, or second renders `08`/`09`, bash's octal parse errors → `age=` empty → the row is skipped → **selftest fails with "clock overdue check missed the stale WAITING row"**. Guaranteed 08:00–09:59 local, ~15% of runs otherwise. The fix is `10#$(date +%H)` etc. (+ a deterministic selftest fixture per the gate rule above).
- **selftest writes `since:` timestamps in UTC (`date -u`) but clock/watcher age them in local time** — mixed convention; harmless for detection (ages inflate/deflate by the UTC offset) but wait for the window if debugging overdue checks.
- `eval.sh`, `run-server-matrix.sh` need `git`, `python3`, `curl`; the Windows `.ps1` twins have no bash/python needs.

## Where things live

- `docs/workflow/` — harness-neutral core: `anchors.md`, `control-plane-pm.md`, `parallel-agents.md` (claims/tokens/timing constants), `async-inputs.md` (polling + inbox), `control-plane-instructions.md` / `worker-instructions.md` (boot procedures), `verify-duties.md` / `worker-close.md`, `conflicts.md` (claim contention ladder), `delivery.md`, `reporting-instructions.md`, `metrics.md`, `permissions-manifest.md`, `keys.md`. `docs/workflow/dev/` = dev-only (`core-spec.md`, `layers.md`, `adopt-decisions.md`); `docs/superpowers/` = dated plan/report records.
- `.history/_bin/<platform>/` — toolkit scripts; `.history/_bin/README.md` is the per-script authority.
- `.history/_templates/` — scaffold seeds (TASK_LIST, workers, worklog, qa, review, plan, inbox, brief, intake, api-config, api-index, hook).
- `.workflow-agent/` — Claude config: `commands/` (thin slash triggers: `/control-plane`, `/worker`, `/shutdown`, `/grill`, `/helper`), `skills/` (`workflow-init`, `spawn-worker`, `pre-test-review`, `plan-review`, `test-result-review`, `requirements-grill`), `hooks/` (domain-guard, phase-done, wake-gate), `settings.json`.
- `.workflow-agents/` + `.workflow-codex/` — Codex config (generated skills + `hooks.json`/`config.toml`).
- `dump/deleted-in-v6.6*/` — archived design drafts.
