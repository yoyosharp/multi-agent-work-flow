# Codex entry point

This repository contains the v7 multi-agent workflow application
(`app/`, version 7.0.6). Use the v7 application-driven workflow; pre-v7
workflow files, scripts, docs, and locks are archived under
`archive/pre-v7/` and are not entry points.

## Starting a workflow role

When the user asks you to operate as a workflow agent:

1. Connect to the MCP server named `workflow`.
2. Load the role instruction from `workflow://instructions/<role>`.
3. Capture your Codex thread UUID before declaring:
   `$env:CODEX_THREAD_ID` in PowerShell (or `$CODEX_THREAD_ID` in POSIX
   shells). Pass it as `session_id` to `declare_role`. If it is empty,
   say so at boot: without `session_id` there is no push wake.
4. Call `declare_role` with the role, your harness pid (walk up from
   `$PPID` to the `codex` ancestor; never pid 0), harness `codex`, and
   `cwd` set to the current working directory. Keep the returned
   `agent_id` and pass it on subsequent tool calls.

The project-scoped Codex entries are installed under
`.agents/skills/<name>/SKILL.md`: `control-plane` (role `plane`),
`worker`, ~~`reviewer`~~, `grill` (role `scoper`), `helper`, and
`shutdown`. Invoke them as `$control-plane`, `$worker`, ~~`$reviewer`~~ad,
`$grill`, `$helper`, and `$shutdown`. The equivalent Claude Code
entries live under `.claude/commands/`; `.workflow/boot-instruction.md`
is the harness-neutral fallback boot instruction.

This checkout is the app source tree, not an adopted project. The
`.agents/`, `.codex/`, and `.workflow/` project-scoped files appear
after the project is initialized with
`workflow-app init --harness codex`. Do not substitute legacy paths or
scripts when those installed entries are absent.

## Wake and inbox routine

On a workflow wake, pull `get_notices` and `get_inbox`, act on pending
items, and acknowledge what you acted on. Scope reads with the role,
`agent_id`, and boot time as required by the loaded role instruction.

## Working in this repository

- Application source: `app/src/workflow_app/`
- Shipped project-scoped static files: `app/bootstrap/`
- Static manifest: `app/static-manifest.json`
- Tests: `app/tests/`; run `workflow-app selftest` for the full
  pytest + MCP contract + eval check.
- After a schema or seed change, run `workflow-app update`; after a
  shipped static-file change, regenerate the static manifest and
  validate with `workflow-app drift-check`.
- Edit source/templates under `app/`, never installed copies in an
  adopted project; `drift-check --repair` restores those from the
  manifest.
- Do not commit `app/.env` or database credentials. Do not push to
  `main`, create tags, or create Releases unless the user explicitly
  authorizes it.

## Decision base: follow the app's instructions; this repo is reference only

This checkout (`board/fastapi-react-bff`) is the upgrade workspace for the
workflow-app. When reasoning about workflow behaviour — roles, guards, gates,
forms, transitions, wake/inbox, instructions — treat the instructions the
running app gives you as the source of truth:

- Your role instruction loaded from the app (`workflow://instructions/<role>`)
  and the app's tool responses/board state govern. Follow them as given.
- This repository is a reference for the upgrade work only. Do not derive
  current workflow behaviour, rules, or instruction text from this tree's
  `app/`, `AGENTS.md`, `README.md`, `ADOPT.md`, version markers, tests, or
  static files — they describe the upgrade target, not what the app does now.
- Do not reverse-engineer the running app (its installation, source, DB, or
  files) to answer a workflow question. If the app's instruction and this tree
  disagree, the app's instruction wins: report the divergence to the human
  instead of reconciling it yourself.