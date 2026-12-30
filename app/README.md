# v7 workflow application — v7.0.6 fix1

## 1. Overview

Application-driven orchestration. The plane stays the orchestrator; this app
holds the state, the tools, and the DB, and provides deterministic tools via
MCP/CLI that the plane calls. The plane decides; the tool executes and reports.

- Version: **v7.0.6 fix1**
- Design: `~/workspace/v7-design.md` (and the live record
  `~/workspace/workflow-app-adaptation-draft.md`)
- Build plan: `~/workspace/v7-build-plan.md` (10 phases, 0–9)
- Acceptance checklist: `~/workspace/v7-usecases.md`
- Branch: `application-driven` (from main `ef797ccc`); v7 is the first node of
  the new tree. v6.x stays the live line until the user decides v7 replaces it.

## 2. Prerequisites

Before installing, a fresh machine needs all of these. The MCP server
cannot run without them — they were previously left implied, which cost
real install time on the work PC.

- **Python ≥ 3.12** — `pyproject.toml` requires it (`requires-python = ">=3.12"`).
  Check: `python3.12 --version`
- **Postgres 16, running, with a `workflow` role and database** — the
  app default is `localhost:5432/workflow` as user `workflow` (see §3.2
  for how the connection is declared). The install method is per
  machine: OS packages where `postgresql-16` exists, a source build where it
  does not. The package README states only the general prerequisite — a
  running Postgres 16 — not the machine-specific install steps.
  Check: `psql "postgresql://workflow@localhost:5432/workflow" -c "select 1"`.
  The `workflow` role also needs **CREATEDB** for `selftest` — one-time,
  run as the postgres superuser: `ALTER USER workflow CREATEDB;`. That is
  a slight privilege increase on the app user, the standard trade-off for
  a dev/test setup: the selftest creates and drops its scratch DBs as
  that user, with no privilege escalation (no sudo).

### If you don't have the user yet

Run these once, as the postgres superuser (`sudo -u postgres psql`),
before the install — only when there is no `workflow` role yet:

```sql
SELECT 1 FROM pg_roles WHERE rolname = 'workflow';   -- 1 row = it exists, skip the rest
CREATE USER workflow WITH PASSWORD '<password>';
CREATE DATABASE workflow OWNER workflow;
ALTER USER workflow CREATEDB;   -- needed for the selftest scratch DB
```
- **The app's Python dependencies, installed in `app/`** — these are the MCP
  server's dependencies, not optional extras:
  `pip install -e ".[dev]"` provides `psycopg[binary]>=3.2` and `mcp>=1.0`
  (plus `pytest>=8.0` for dev). This is the step that makes `workflow-app mcp`
  able to serve tools.
- **git** — to clone the repo and check out `application-driven`.
- **Claude Code or Codex, installed** — only needed if you register the MCP
  server into a harness from the board settings (see §4). No other harness
  is offered.
- **`workflow-app` runnable** — the MCP registration and the installed
  hook scripts record the absolute path of the app binary, so neither
  depends on PATH. PATH is only for your own shell convenience (see
  §3.5). Check: `<app-folder>/app/.venv/bin/workflow-app version`

## 3. Install the app

### 3.1 Package installation

```bash
git clone https://github.com/yoyosharp/multi-agent-work-flow.git
cd multi-agent-work-flow
git checkout application-driven
cd app
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

**Python-version trap:** the default `python3` on some machines is 3.10,
which has no `tomllib` (stdlib only from 3.11; `pyproject.toml` requires
≥3.12). `python3 -m venv` does not consult `requires-python`, so pip
installs the package anyway and the failure surfaces only at test time.
Use the Python 3.12 binary explicitly.

Unpacking a tarball or a copied tree instead of cloning? A copy loses the
hook scripts' executable bits — restore them:
`chmod +x app/bootstrap/hooks/*.sh`.

The app lives in `app/` only. No v6 files are touched.

### 3.2 Configure

The package reads its config from a `.env` file in the app folder
(`app/.env`) — it is **not** required to set anything in the
environment. A variable set in the shell wins over the same key in the
file. Only `WORKFLOW_*` keys and the DB connection parts (`db_url`,
`db_username`, `db_password`) are read from the file.

Declare the DB connection with the three parts (the primary way) —
`db_url` is host:port/database:

```bash
cat > .env <<'EOF'
db_url=localhost:5432/workflow
db_username=workflow
db_password=<password>
EOF
```

The app builds the DSN from them
(`postgresql://{db_username}:{db_password}@{db_url}`); the password is
omitted when empty (trust auth). A full `WORKFLOW_DB_DSN` still works
as a fallback when the parts are absent, so existing `.env` files keep
working — but the parts are the way to declare it.

The `.env` file holds the DB credentials — it is gitignored (see
`app/.gitignore`) and must never be committed. Other `WORKFLOW_*`
settings (`WORKFLOW_BOARD_HOST`, `WORKFLOW_BOARD_PORT`,
`WORKFLOW_MCP_PORT`, `WORKFLOW_RUN_DIR`, `WORKFLOW_HARNESS`) work the
same way, in the file or the environment. The file is `app/.env` by
default; `WORKFLOW_DOTENV_PATH` overrides the location.

### 3.3 Verify — before install

Verification does **not** need `install`. `selftest` is fully standalone:
it creates its own scratch DB (`workflow_selftest`), applies migrations
+ seeds to it, and runs pytest + the MCP contract + eval there — no
project, no node, no install receipt needed. It creates the scratch DB
as the DSN user, so the `workflow` role needs CREATEDB (see §2).
`eval` runs against the configured DSN and needs the schema + seeds, so run `update` first
(`update` itself runs eval as a gate); it creates its own eval project,
so no `install` or project row is needed either.

```bash
.venv/bin/workflow-app update    # schema + seeds; runs eval as a gate
.venv/bin/workflow-app selftest  # pytest + MCP contract + eval; must pass
.venv/bin/workflow-app eval      # scenario suite; must be PASS 14/14, 52 moves
```

Expected: the pytest suite passes and eval is PASS 14/14. If either
fails, stop and report it — do not proceed to the install.

### 3.4 Install command

```bash
.venv/bin/workflow-app install --env db_url=localhost:5432/workflow --env db_username=workflow --env db_password=<password>
```

This writes the `--env` pairs into the `.env` file (see §3.2) and applies
them to this run, then connects to the DB, runs the migrations, applies
the seeds (the form registry, the transition table, the role templates,
the global ladder constants), runs eval as a gate — a failing eval exits
non-zero and the node is NOT registered — registers the node, creates a
fixed **sample** project, and prints a summary. `--env` is repeatable
(`KEY=VALUE`); it takes the DB parts (`db_url`, `db_username`,
`db_password`) and any `WORKFLOW_*` key, so the connection can be set at
install time without hand-editing the file. Only `WORKFLOW_*` keys and
the three DB parts are accepted (a full `WORKFLOW_DB_DSN` works too, as
a fallback when the parts are absent).

The sample project is fixed: project id `sample`, name "Sample project
(created by install — not a real project)", no repo. It exists so the
board and the tools always have a project to work with; it is NOT a real
project. `install` creates only the sample project, never a real project.
A real project is registered separately with `init` (see §5).

### 3.5 Run

Start the application (PATH registration is optional convenience —
the MCP registration and hooks record the absolute binary path):

```bash
export PATH="$PWD/.venv/bin:$PATH"   # or add it to your shell profile
workflow-app version
workflow-app boot       # daemon: MCP on 127.0.0.1:8792, board on 127.0.0.1:8791
workflow-app shutdown   # stop the daemon (fire-and-forget)
workflow-app pause      # pause everything on this node cleanly (update / machine shutdown prep)
workflow-app pause --wait --timeout 300  # ...and block until agents report held or go stale
workflow-app pause --resume  # release the pause; agents resume on next wake
workflow-app logs       # daemon log tail (--follow streams it live, --lines N)
workflow-app collect-tokens  # ingest Claude transcript token usage (daemon does this each heartbeat)
```

Board: http://127.0.0.1:8791 — task list, task detail, pending gates,
summary, and (left menu) Settings. It reads the live DB and answers 503
when the DB is unreachable (fail closed). The board is deliberately
bare-bones: one small inline `<style>` block (sans-serif, table borders,
warning background), no stylesheet, no JS. It will look plain — that is
the board, not a broken page. If the nav (Tasks / Pending gates /
Summary / Status / Settings) and the task table are there, it is working.

The MCP port http://127.0.0.1:8792 is not a web page — it is the MCP
protocol endpoint (streamable HTTP). A browser GET returns "not found"
because there is no page there and GET is not an MCP request. That is
expected. The real check is an MCP client connecting; any HTTP response
(rather than "connection refused") means the server is up.

## 4. Register the MCP server

On the board, open **Settings** (left menu). The page has two separate
items, each with its own form and button — the MCP registration and the
hooks/guard install are independent and can happen in either order:

- **MCP registration — global.** Pick the harness (Claude Code or Codex
  only) and click **Register**. The workflow MCP server is registered
  once, in the harness's global config, and serves all projects — no
  project is picked here. One server, not one per project.
  - **Claude Code:** the user-level MCP configuration (`~/.claude.json`).
  - **Codex:** the user-level configuration (`~/.codex/config.toml`).
  The registration records the absolute path of the running app binary
  (never the bare name, so it does not depend on PATH; re-registering
  updates a stale bare-name entry). The harness spawns it per session
  (stdio), or point the MCP client at the daemon's streamable HTTP
  endpoint (http://127.0.0.1:8792) while `boot` is running.
- **Hooks / guard — project-scoped.** Pick the project (the project select
  is the confirmation of which project the install targets, and the page
  shows the project's repo directory), pick the harness, and click
  **Install**. The per-harness domain-guard hook (and the wake-gate hook,
  for Claude Code) is installed into the selected project's repo dir, and
  fires only for that project:
  - **Claude Code:** `<project>/.claude/settings.json` (the hook entries)
    + `<project>/.claude/hooks/` (domain-guard, wake-gate) +
    `<project>/.claude/commands/` (declare-set commands).
  - **Codex:** `<project>/.codex/hooks.json` + `<project>/.codex/hooks/`
    (domain-guard) + `<project>/.agents/skills/<name>/SKILL.md`
    (declare-set Codex skills).

The guard stays project-scoped: a session outside the project never sees
the hooks. Codex loads project-scoped configuration only for trusted
projects — trust the project in Codex or the hooks are silently ignored.
There is no global install of the hooks and no fallback to one: a piece
with no project-scoped mechanism is refused, not installed globally.

Neither `install` nor `init` registers the MCP server — the board
Settings page is the only way. `init` does not depend on the MCP
registration: registering a project and registering the MCP server are
independent and can happen in either order.

Starting an agent in a project (human-launched): the declare-set commands
are installed project-scoped for both harnesses, mirroring the same five
entry points — `control-plane`, `worker <task-id>`, `grill` (scoper),
`helper`, and `shutdown`. Claude Code reads them as `/control-plane`,
`/worker <task-id>`, `/grill`, `/helper`, and `/shutdown` under
`.claude/commands/`. Codex receives the matching Codex-specific repo skills
in `.agents/skills/<name>/SKILL.md`, invoked as `$control-plane`,
`$worker`, `$grill`, `$helper`, and `$shutdown`. Each is a thin boot
sequence: connect to the `workflow` MCP server, load the role instructions
from `workflow://instructions/<role>`, and declare the role with that
harness (the project is resolved from the session cwd; within a harness,
entry bodies are identical in every project). `.workflow/boot-instruction.md`
remains the harness-neutral fallback boot entry.

Helper is human-declarable only: an agent cannot declare or register
itself as helper. The human binds a live session pid as helper from the
board (Projects -> Helper binding) or the CLI
(`workflow-app bind-helper --pid <pid> --harness <harness> --project-id
<project-id>`; revoke with `unbind-helper`). The binding names the
process itself (start time recorded), so a reused pid does not inherit
it, and it does not expire on heartbeat age. A bound helper may write
workflow files (settings and hooks included) but never project files;
the secrets and destructive-shell rules still apply.

## 5. Migrate a project

`migrate` moves a project onto the current workflow version
(`workflow-app migrate --name <project-id> [--backup <dir>]
[--normalized <dir>]`). It checks the project's applied workflow version
first, then takes one of two paths. There is no separate rehearsal step —
this command is the migration process.

### 5.1 Register the project first (`init`)

If the project is not registered yet, register it before migrating — the
migration needs the project row to exist:

```bash
workflow-app init --name <project-id> --location <path-to-project-root> --harness <claude|codex>
```

- `--name` is the project_id: user-defined, unique. The command fails
  fast if it is missing, already exists, or violates the format.
- `--location` is the project root dir: it must exist; the command fails
  fast if it does not.
- `--harness` is `claude` or `codex`: recorded with the project, so the
  app knows which spawn adapter and hook adapter to use for its workers.

Use the full, explicit flag names — no short single-letter flags.

A fresh `init` does, in order: connect to the DB; check the repo dir
exists and no project with that id already exists (refuse otherwise,
fail closed); create the project row (project_id, name,
repo=`<dir>`); seed the project's config rows from the global defaults;
serve the static resources into the project dir (project-scoped: the
per-harness domain-guard hook, the static skill / minimal boot
instruction, and any other static resources); confirm the project is
registered.

`init` does NOT run migrations, register the node, install the MCP
registration, or import history. It does NOT depend on the MCP
registration (see §4).

### 5.2 Post-v7 project: replace the static files

If the project's applied workflow version is post-v7, `migrate` replaces
the static files in the project dir, using the static manifest (see
§5.6). That is the whole migration: role instructions, the assembled
instruction, tools, task state, and config live in the DB and are served
by the MCP server, so they update automatically when the app updates.
The DB schema update is done once by the app's `update` command, not
per project (see §7).

### 5.3 Pre-v7 project: fail-fast prerequisites

If the project's applied workflow version is not post-v7, `migrate`
checks three preconditions and refuses with a specific instruction for
each:

1. **No valid backup** — `migrate` refuses and tells you to run `backup`
   first:

   ```bash
   workflow-app backup --out <dir>
   ```

   A backup holds `db.dump` (a `pg_dump` custom-format dump of the whole
   DB — all workflow state), `instruction-files/` (a copy of the shipped
   `app/bootstrap/` tree plus the installed hook scripts), and
   `manifest.json` (app version, DB name, timestamp, applied migrations,
   per-table row counts, sha256 per file). Take it after `update` and
   before the import; the import refuses without a valid backup.

2. **Data not normalized** — `migrate` refuses, serves the normalization
   instruction into the project dir, and tells you to do the
   normalization first — and to stop the app. The normalization is done
   by an agent (the `/helper` is the best case; if it is not available,
   another agent), not a script. The instruction is a versioned static
   resource shipped with the app (v7.0.1), so it matches the current
   importer's expected dialect. The normalized data is written in a
   different folder; the source `.history/` is never modified. Read the
   normalization report before importing.

3. **Backup exists and the data is normalized, but the app is running**
   — `migrate` refuses and tells you to stop the app first
   (`workflow-app shutdown`).

The migration window must be quiet: when the app is down, all agents go
stale and the tools fail closed, so nothing writes to the DB. The flow
is: stop the app → backup → import → (restore if needed) → start the app
again. The backup, import, and restore are CLI commands that connect to
the DB directly and do not need the app running.

### 5.4 If all pass: the import

When the preconditions pass, `migrate` runs the import (the current
import script) on the normalized data. The underlying command can also be
run directly:

```bash
workflow-app import-history --history <dir> --project-id <id> --backup <dir>
```

Read the printed report before proceeding: counts per table, the skipped
tasks with reasons, the missing artifacts, and the unmatched files. A
non-zero count in any of the three lists is expected to be small and
explainable. The import runs in one transaction and refuses a second run
(one-time only, per project). The importer never writes to `.history/`
— it is read-only on the source.

Then open the board (http://127.0.0.1:8791) and check the imported tasks
are there with the right statuses and phases.

To undo the import and return to the pre-import state:

```bash
workflow-app restore --backup <dir> --confirm
```

`restore` is `pg_restore --clean` — a full DB replacement, replacing all
rows with the backup's contents; there is no partial un-import. Any
progress from other tasks made after the backup was taken (during the
migration window) is removed when you restore, which is why the window
must be quiet (§5.3). Keep the backup directory until the import is
verified. `restore` does not touch `.history/` and does not restore agent
sessions or locks (local-only); schema changes made after the backup are
not in the dump — re-run `update` after a restore.

If the import itself throws, its transaction rolls back and no receipt is
committed, so a re-import needs no restore — a restore is only needed
when an import "completes" with a bad result and its receipt is
committed.

### 5.5 Remove the pre-v7 leftovers

The import landing is not the end of migration. The repo still carries
the v6 surface, and an agent that finds it can boot through the legacy
path and fight the v7 guard. After the import verifies and before the
first v7 boot, move the leftovers to `.v6-attic/` (recoverable;
permanent deletion is the human's call):

- `.claude/skills/` v6 workflow skills; `.claude/commands/` extras beyond
  the v7 declare set; `.claude/plane.lock`, `.history/plane.lock`;
  `.claude/` settings `.bak` files
- `docs/workflow/**`; `.history/_bin/{linux,mac,windows}/`
- `.workflow/` when it is a nested v6 template clone (own `.git`)
- `.agents/skills/` extras beyond the v7 Codex declare set (`plane`,
  `requirements-grill`, `workflow-init`, …)
- watcher crontab / Task Scheduler poll entries

Flag for human edit: v6 pointers in `CLAUDE.md` / `AGENTS.md`. Keep
`.history/` task dirs, `.worktree/`, `0.scratch/`, project code, and
the v7 static files. `init` and `migrate` print a warning naming the
markers they detect; a clean migration ends with no warning. The full
instruction for the migrating agent is in the normalization
instruction `migrate` serves into the project.

### 5.6 The static manifest

The app ships `static-manifest.json`: the app version plus the static
files (paths + sha256). The project records which version's static files
it has, as an installed manifest in the project dir. The replace
mechanism reads the installed manifest and the current manifest, computes
the diff (add / delete / modify / rename), and applies it to the project
dir. The manifest is versioned with the app — shipped with the release,
always in sync with the shipped files. It is used by the post-v7
migration (§5.2) and by the drift-check repair:

```bash
workflow-app drift-check [--repair]
```

`drift-check` compares the installed static files in a project dir
against the shipped copies (via the manifest); `--repair` applies the
diff.

## 6. What not to do

- Do **not** point `import-history` at the live `.history/` as a trial.
  The live migration is a separate step.
- Do **not** push to `main`, and do not create a tag or Release. Build,
  push, helper guide, tag, and Release are separate authorisations.
- Do **not** commit the `.env` file. It holds the DB credentials and is
  gitignored for that reason.
- Do **not** hand-edit the shipped static files in a project dir and
  expect the edits to stick — `drift-check --repair` restores them from
  the manifest (see §5.6).

## 7. `update` — the app-level operation

The app-level operation (apply pending DB schema migrations + seeds +
eval gate) is the `update` command. It was previously named `migrate`;
that name now means project-migration only (§5).

```bash
workflow-app update
```

`update` connects to the DB, applies pending migrations, applies the
seeds, and runs eval as a gate (exit non-zero if eval fails). It does not
register the node, create a project, or touch the MCP registration or the
bootstrap. Run it after a restore if the schema changed since the backup
(see §5.4), and after updating the app package.

## 8. MCP server

The app is an MCP server (mcp 2.x, `MCPServer`). Two transports, one server:
stdio (`workflow-app mcp`, the harness spawns it per agent session) and
streamable HTTP on 127.0.0.1:8792 (the daemon serves it; `WORKFLOW_MCP_PORT`
overrides the port). The server is registered globally into a harness
from the board Settings page (see §4) — one registration serves all
projects. There is no CLI install of the MCP server: neither `install`
nor `init` registers it.

Resources (the role instructions come from the `agent_roles` table):
- `workflow://instructions/{role}` — the static role template (plane, worker,
  helper, scoper).
- `workflow://assembled/{role}` — the assembled instruction without a task
  (the plane case: template + transition table + config).
- `workflow://assembled/{role}/{task_id}` — the assembled instruction for a
  task (template + the task's form at its recorded version + transition table
  + config + task state).

Tools (34 with the ack_notice fix; 33 at v7.0.5; 31 at v7.0.1): read tools — `list_tasks`, `get_task`, `get_notices`,
`get_inbox`, `list_forms`, `get_form`, `health_check`, `status`, `metrics`;
lifecycle tools — `create_task`, `update_task`, `transition`, `claim`,
`ratify`, `closecheck`, `declare_role`, `register_agent`, `load_config`,
`spawn`; worker tools — `submit_artifact`, `log_work`, `send_inbox`,
`ask_qa`, `request_review`, `record_review`, `prepare_delivery`,
`fill_decision`, `release_decision`, `ack_decision`, `ack_notice`, `resolve_slot`,
`node_pause` (pause/resume the node cleanly; plane-only)
(decisiveness Qn/Dn/Fn attempts, self-resolutions, escalations), `heartbeat`,
`liveness`. Read tools take an id cursor (`after_id`, primary) and a time
filter (`since`); `list_tasks` also takes status / form / project filters
and a limit (default 50, max 200). `get_inbox` defaults to pending
(HELD + RELEASED; CONSUMED history is opt-in via `status`), list bodies
are previews with a detail fetch by `inbox_id`, and `ack_decision` / `ack_notice` are the
addressed role's acks — plane and worker each consume their own inbox rows and notices (ack_notice single by notice_id, bulk by notice_type/before; spawn notices refused), so pending again means unacked and the wake-gate can block empty wakes. `declare_role` blocks re-declaring a
different role, resolves the project from `cwd` when no `project_id` is
given, and refuses `helper` (human-declarable only, bound by pid from
the board/CLI); `register_agent` is idempotent and refuses `helper` the
same way; both refuse an agent whose node was not registered via
`install`, and refuse a pid the human has bound as helper until it is
unbound. An unregistered caller counts as the plane (unclaimed = plane).

### Context-tax trim (role-filtered tools)

`workflow-app mcp --role plane|worker|helper|scoper` (or
`WORKFLOW_MCP_ROLE`) exposes only that role's tools
(`assembly.ROLE_TOOL_NAMES`): measured schema chars all 33,769 →
plane 30,515 (33 tools), worker 19,082 (22), helper 10,533 (14),
scoper 9,332 (12). Activation is by environment, one registration: app-spawned
sessions get `WORKFLOW_MCP_ROLE` set per spawn
(`adapters._launch`); human-started sessions set it before launching
the harness (`$env:WORKFLOW_MCP_ROLE='worker'; codex` /
`WORKFLOW_MCP_ROLE=worker codex`). Never register per-role servers
side by side in one global config — every session loads both.
Verify on one session: worker tool count 22 vs 37 unfiltered.
Default (unset) stays all 37
tools; the daemon HTTP endpoint always serves all (role unknown at
connect). Filtering is exposure only — per-call role enforcement is
unchanged. Other MCP servers (e.g. Idea, kept for code discovery)
are untouched. Codex Apps built-in trim and the
`model_auto_compact_token_limit_scope = "body_after_prefix"` trial
are harness-profile guidance in the same fragment comments: verify
by first-request input tokens, one session first, old profile is
the rollback.

## 9. Local dev setup (this VM)

Postgres is installed from the OS packages (cluster `16/main`, port 5432).
Create the database and role once:

```bash
sudo -u postgres psql -c "CREATE ROLE workflow LOGIN;"
sudo -u postgres psql -c "CREATE DATABASE workflow OWNER workflow;"
```

Local connections to the `workflow` database are trusted (see the cluster's
`pg_hba.conf` — dev only, localhost only). The app reads its DSN from the
`.env` file in `app/` (or `WORKFLOW_DB_DSN` in the environment, which wins).

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/workflow-app update    # schema + seeds; runs eval as a gate
.venv/bin/workflow-app selftest  # standalone: own scratch DB; must pass
.venv/bin/workflow-app install   # connect, create the schema, seed, register the node, create the sample project
.venv/bin/workflow-app boot      # start the daemon (Ctrl-C / workflow-app shutdown to stop)
.venv/bin/workflow-app shutdown  # signal the running daemon (fire-and-forget)
.venv/bin/workflow-app mcp      # serve the MCP server over stdio (the harness spawns it)
.venv/bin/pytest                 # tests
```

Stop Postgres when the app is not running (this VM is tight):

```bash
sudo pg_ctlcluster 16 main stop   # start with: sudo pg_ctlcluster 16 main start
```

## 10. Layout

- `src/workflow_app/` — the app: `config.py` (env + `.env` config),
  `db.py` (the engine port + Postgres implementation), `migrate.py` (versioned
  migrations; the app-level command is `update`), `daemon.py` (process
  lifecycle + MCP over HTTP), `cli.py` (install / init / update / migrate /
  backup / import-history / restore / boot / shutdown / pause / mcp / board / eval /
  selftest / drift-check / version), `roles.py` (declare_role / register_agent /
  role enforcement), `tools.py` (read tools), `assembly.py` (assembled
  instruction), `mcp_server.py` (the MCP server: resources + tools),
  `bootstrap.py` (project-scoped harness install: hooks, static commands,
  and guard — the MCP registration is global, board-only), `board.py` (the board, incl. the
  Settings MCP registration (global) and hook install (project-scoped)),
  (the `.history/` importer, used by `migrate` / `import-history`).
- `migrations/` — `NNNN_name.up.sql` / `.down.sql` pairs, applied in order,
  recorded in `schema_migrations` with a checksum.
- `seeds/` — seed data (form registry, transition table, agent roles, config
  defaults). Phase 1.
- `board/` — the server-side rendered board. Phase 5.
- `bootstrap/` — the shipped static resources (hook scripts, Claude
  commands, Codex skills, boot instruction, normalization instruction).
  Installed project-scoped only.
- `static-manifest.json` — the shipped manifest for the static resources:
  app version + the static files with paths + sha256 (see §5.6).
- `tests/` — the test suite (selftest + eval grow here). Phase 8.

## 11. What is NOT here

No tag, no Release, no helper guide — those are separate authorisations.
No v6 files are touched; the v7 app lives under `app/` only.
