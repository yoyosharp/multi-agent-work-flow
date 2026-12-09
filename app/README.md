# v7 workflow application

Application-driven orchestration. The plane stays the orchestrator; this app
holds the state, the tools, and the DB, and provides deterministic tools via
MCP/CLI that the plane calls. The plane decides; the tool executes and reports.

- Design: `~/workspace/v7-design.md` (and the live record
  `~/workspace/workflow-app-adaptation-draft.md`)
- Build plan: `~/workspace/v7-build-plan.md` (10 phases, 0–9)
- Acceptance checklist: `~/workspace/v7-usecases.md`
- Branch: `application-driven` (from main `ef797ccc`); v7 is the first node of
  the new tree. v6.x stays the live line until the user decides v7 replaces it.

## Stack

- Python 3.12, `psycopg` (v3), the MCP Python SDK.
- Postgres, hosted locally first (central DB, sync-first). The DB connection is
  a port (`workflow_app.db.Engine`) — the app never talks to an engine
  directly, so the engine is swappable behind it.

## Local dev setup (this VM)

Postgres is installed from the OS packages (cluster `16/main`, port 5432).
Create the database and role once:

```bash
sudo -u postgres psql -c "CREATE ROLE workflow LOGIN;"
sudo -u postgres psql -c "CREATE DATABASE workflow OWNER workflow;"
```

Local connections to the `workflow` database are trusted (see the cluster's
`pg_hba.conf` — dev only, localhost only). The app reads its DSN from
`WORKFLOW_DB_DSN` (default `postgresql://localhost:5432/workflow`).

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/workflow-app init      # connect, create the schema, record the version
.venv/bin/workflow-app boot      # start the daemon (Ctrl-C / workflow-app shutdown to stop)
.venv/bin/workflow-app shutdown  # signal the running daemon (fire-and-forget)
.venv/bin/workflow-app mcp      # serve the MCP server over stdio (the harness spawns it)
.venv/bin/pytest                 # tests
```

## MCP server (Phase 2)

The app is an MCP server (mcp 2.x, `MCPServer`). Two transports, one server:
stdio (`workflow-app mcp`, the harness spawns it per agent session) and
streamable HTTP on 127.0.0.1:8792 (the daemon serves it; `WORKFLOW_MCP_PORT`
overrides the port).

Resources (the role instructions come from the `agent_roles` table):
- `workflow://instructions/{role}` — the static role template (plane, worker,
  helper, scoper).
- `workflow://assembled/{role}` — the assembled instruction without a task
  (the plane case: template + transition table + config).
- `workflow://assembled/{role}/{task_id}` — the assembled instruction for a
  task (template + the task's form at its recorded version + transition table
  + config + task state).

Tools (Phase 2): `list_tasks`, `get_task`, `get_notices`, `get_inbox`,
`list_forms`, `get_form`, `declare_role`, `register_agent`. Read tools take an
id cursor (`after_id`, primary) and a time filter (`since`); `list_tasks` also
takes status / form / project filters and a limit (default 50, max 200).
`declare_role` blocks re-declaring a different role; `register_agent` is
idempotent; both refuse an agent whose node was not registered via `init`.
An unregistered caller counts as the plane (unclaimed = plane).

Stop Postgres when the app is not running (this VM is tight):

```bash
sudo pg_ctlcluster 16 main stop   # start with: sudo pg_ctlcluster 16 main start
```

## Layout

- `src/workflow_app/` — the app: `config.py` (env config + ladder constants),
  `db.py` (the engine port + Postgres implementation), `migrate.py` (versioned
  migrations), `daemon.py` (process lifecycle + MCP over HTTP), `cli.py` (init /
  migrate / boot / shutdown / mcp), `roles.py` (declare_role / register_agent /
  role enforcement), `tools.py` (read tools), `assembly.py` (assembled
  instruction), `mcp_server.py` (the MCP server: resources + tools).
- `migrations/` — `NNNN_name.up.sql` / `.down.sql` pairs, applied in order,
  recorded in `schema_migrations` with a checksum.
- `seeds/` — seed data (form registry, transition table, agent roles, config
  defaults). Phase 1.
- `board/` — the server-side rendered board. Phase 5.
- `tests/` — the test suite (selftest + eval grow here). Phase 8.

## What is NOT here

No tag, no Release, no helper guide — those are separate authorisations.
No v6 files are touched; the v7 app lives under `app/` only.
