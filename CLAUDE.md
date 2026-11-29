# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repository is

This is the **source repository for a harness-agnostic multi-agent workflow template** ("control-plane / parallel-agents"), not a runnable application. There is no build system, package manifest, or conventional unit-test suite. The product is a package of markdown specs, shell/PowerShell scripts, and agent-config (Claude Code + Codex) that gets **adopted into other projects** — see `ADOPT.md` (the adoption/migration guide) and `README.md`.

The workflow coordinates multiple AI-agent sessions on one codebase: a **control plane** (registry + verifier, never edits task code) dispatches and ratifies **worker** sessions (one phase per task), with a **scoper** (pre-intake grilling) and a **helper** (fixes the workflow install itself). Two harnesses are supported: Claude Code (`.agent/` maps to `.claude/`) and Codex (`.agents/` + `.codex/`).

## Big-picture architecture (requires reading several files to see)

- **Binding layer = behavioral anchors, not document text.** `docs/workflow/anchors.md` is the single page every role reads IN FULL before anything else at boot. It defines the B1–B6 evidence anchors (gate-output tail, labeled claims, handoff block, boundary routing, root-cause line, charter boundary) and the authority order: **anchors > toolkit (`.history/_bin/`) > project facts > charter**. Skills and plans are guidance, not law — what binds at CLOSE is the anchor evidence, checked mechanically.
- **The 7-layer model** in `docs/workflow/layers.md` describes how the specs split: Core (task workflow/gates), Implementation (role procedures + toolkit), Memory (record schemas + write-ownership), Enforcement (domain-guard hook + gates + selftest), I/O (board/status/relays), Bootstrap (adopt/migrate/init), Auditability (metrics/eval/tokens).
- **The toolkit is the only sanctioned means for repeated actions.** `.history/_bin/{linux,mac,windows}/` ships the same inventory per platform (tick, runner, plane-poll, boot, shutdown, server, api, evidence, closecheck, delivery, scaffold, init, status, stale, relays, chain, lock, selftest, eval, tokens, …). One exact allowlisted invocation per script; composed shell that prompts repeatedly means a missing tool (surface it, don't re-compose). Windows = PowerShell 5+ (`powershell -File .history\_bin\windows\<script>.ps1`); linux = bash reference impl; mac = bash-BSD.
- **The domain-guard hook enforces role write-boundaries before each call.** `.agent/hooks/domain-guard.sh` (wired in `.agent/settings.json` PreToolUse; PowerShell port + `.codex/hooks.json` for Codex) derives a session's role from the `declare-role` registry (`.history/_sessions/<pid>`) → `WORKFLOW_ROLE` env → cwd. Plane writes only `.history/`; worker only its worktree + task dir; scoper only `.history/_pending/`; helper only the workflow install; secrets and destructive shell (including raw `kill`) are blocked for every role. `0.scratch/` is writable by every role for reports.
- **All durable state lives on disk under `.history/`**, never in conversation memory. `TASK_LIST.md` (plane-only writes), per-task dirs (`<date>-<slug>/` with `qa.md`, `review.md`, `worklog.md`, `inbox.md`, `workers.md`, `plan.md`), and `.history/_templates/` (scaffold seeds) are the stop/resume medium. Ledgers are append-only with machine-read `state:` lines; the claim token lifecycle is DECLARE → GRANTED → EXECUTING → RELEASED/STALE/CHALLENGED/REVOKED.
- **`.agents/` is generated, never hand-edited.** It is produced from `.agent/` (single source) by the Codex scaffold step in `ADOPT.md` §3 step 6. The `selftest` drift gate proves they match; if it fails, re-run the generation.

## Key commands

There is no build/lint. Verification is via the fixed scripts (run from the repo root):

```sh
# Gate self-test — run after ANY gate change and before adopting a package update. Must print SELFTEST-PASS.
bash .history/_bin/linux/selftest.sh
powershell -File .history\_bin\windows\selftest.ps1

# 44-scenario eval — proves a fresh install behaves identically on a second project/machine. EVAL-PASS = 0 failures.
bash .history/_bin/linux/eval.sh

# Native Windows server-lifecycle probe (no WSL/Python/curl/tmux). Target 19 pass / 0 fail.
powershell -NoProfile -ExecutionPolicy Bypass -File .\run-server-matrix.ps1

# Change probe (idempotent diff; second run with no changes prints nothing) and status table.
bash .history/_bin/linux/tick.sh --diff
bash .history/_bin/linux/status.sh

# First-boot / repair init (idempotent, receipted). Windows takes a harness flag, never hardcoded.
bash .history/_bin/linux/init.sh [project-root]
powershell -File .history\_bin\windows\init.ps1 -Harness <claude|codex> -Root <project-root>
```

The platform scripts are `.sh` under `linux/` and `mac/`, `.ps1` under `windows/`. The full per-script purpose table lives in `.history/_bin/README.md`.

## Rules that bind edits to this repo

- **100-line cap**: every agent-facing instruction file stays ≤100 lines; detailed duties branch into linked sub-files (e.g. `verify-duties.md`, `worker-close.md`) rather than growing the main bodies. A selftest line-count check enforces it.
- **A gate that cannot be shown to fail is a broken gate.** Any change adding/editing a mechanical gate (a closecheck anchor scan, a parser, a ladder signal, the API-index merge rule) lands in the same change as its proof-it-fails fixture in `selftest` — run `selftest` and paste the verdict into the worklog.
- **One normative home per rule.** Join-point copies cite the rule by ID and never restate its content; adding an anchor deletes its equivalents elsewhere in the same change. `docs/workflow/core-spec.md` is the minimal binding spec (one line per rule, each citing its normative home); `keys.md` is the frozen key vocabulary (no key exists unless on that table).
- **PowerShell files must be UTF-8 with BOM.** PowerShell 5.1 decodes BOM-less files as ANSI and they fail to parse. Re-save any `.ps1` as UTF-8 with BOM after editing; `init.ps1`/`selftest.ps1` gate this.
- **The `.workflow/` nested clone is pristine upstream**, never hand-edited and never committed (`/.workflow/` in `.gitignore`). Project adaptations live in the installed root files, not in `.workflow/`. Never `git clean -fdx` at the root (it deletes the ignored clone).
- **Slug charset** is `[a-z0-9-]` (hyphens only); underscores collide with the `.` separator convention and break slug parsing.

## Where things live

- `docs/workflow/` — the harness-neutral core: `anchors.md`, `control-plane-pm.md` (core spec), `parallel-agents.md` (claims/tokens/timing constants), `async-inputs.md` (polling + inbox), `control-plane-instructions.md` / `worker-instructions.md` (boot procedures + duties), `core-spec.md`, `verify-duties.md` / `worker-close.md` (branched duty files), `delivery.md`, `reporting-instructions.md`, `metrics.md`, `permissions-manifest.md`, `keys.md`.
- `.history/_bin/<platform>/` — the fixed toolkit scripts (one folder per platform).
- `.history/_templates/` — scaffold seeds (task index, workers ledger, brief, worklog, qa, review, plan, intake, api-config).
- `.agent/` — Claude Code config: `commands/` (thin slash triggers), `skills/` (`workflow-init`, `pre-test-review`, `plan-review`, `test-result-review`, `requirements-grill`), `hooks/`, `settings.json`. Installed to `.claude/` on adoption.
- `.agents/` + `.codex/` — Codex config (generated skills + `hooks.json`/`config.toml`).
- `dump/deleted-in-v6.6/` — archived design drafts and old files, kept for history.
