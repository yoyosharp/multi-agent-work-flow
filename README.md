# Multi-agent workflow — v7.0.5

Application-driven orchestration for coding agents. The control plane
stays the orchestrator and makes the decisions; the application in
`app/` holds the state, the database, and deterministic tools the
plane calls over MCP/CLI. The plane decides; the tool executes and
reports.

Version **7.0.5** is the current stable line, on `main`.

## Layout

- `app/` — the v7 application: MCP server (34 tools, 9 resources),
  daemon (heartbeat, wake, token collector), board UI, CLI
  (`workflow-app`), migrations, seeds, bootstrap static files
  (declare-set commands for Claude Code, skills for Codex, guard
  hooks). See `app/README.md` for the full reference.
- `ADOPT.md` — adopting v7 into a project / updating a machine.
- `archive/pre-v7/` — the pre-v7 (v6.x) file-based workflow package,
  archived as-is. Not installed by v7; kept for reference and
  migration history.

## Quick start

Prerequisites: Python ≥ 3.12, Postgres 16 running with a `workflow`
role/database, git, Claude Code or Codex.

```bash
git clone https://github.com/yoyosharp/multi-agent-work-flow.git
cd multi-agent-work-flow/app
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/workflow-app install --env db_url=localhost:5432/workflow --env db_username=workflow --env db_password=<password>
.venv/bin/workflow-app init --name <project-id> --location <path-to-project-root> --harness <claude|codex>
.venv/bin/workflow-app boot       # daemon: MCP 127.0.0.1:8792, board 127.0.0.1:8791
```

Then register the MCP server from the board Settings page and start
agents with the declare set (`/control-plane`, `/worker <slug>`,
`/grill`, `/helper`, `/shutdown`; Codex: the matching skills).
Full procedure: `ADOPT.md` and `app/README.md`.

## License

PolyForm Noncommercial License 1.0.0 — see `LICENSE`. Free to use,
study, and modify for any noncommercial purpose; commercial use
requires a separate license from the copyright holder.
