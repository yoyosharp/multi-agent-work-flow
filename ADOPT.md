# Adopting the v7 workflow — agent guide

Status: **v7.0.5 (stable), on `main`.** The application lives in
`app/`; pre-v7 (v6.x) material is archived under `archive/pre-v7/`
and is not part of a v7 install.

## Model

Application-driven orchestration: the control plane orchestrates and
decides; the app provides deterministic MCP/CLI tools, holds state in
a central Postgres, and serves the board. Agents load their role
instructions from the app's MCP resources at boot; locally a project
only carries the MCP registration, the declare-set entry points, and
the guard hook adapter (installed static files, drift-checked).

## Per-machine install / update

```bash
git clone https://github.com/yoyosharp/multi-agent-work-flow.git   # or git pull
cd multi-agent-work-flow/app
python3.12 -m venv .venv            # first time only; Python >= 3.12
.venv/bin/pip install -e ".[dev]"
.venv/bin/workflow-app install --env db_url=localhost:5432/workflow --env db_username=workflow --env db_password=<password>
.venv/bin/workflow-app update       # schema migrations + seeds; eval-gated
.venv/bin/workflow-app drift-check --repair
.venv/bin/workflow-app boot         # daemon: MCP 127.0.0.1:8792, board 127.0.0.1:8791
```

Order matters: pull, `workflow-app update`, drift-repair, restart
the daemon, then fresh agent boots. `init` does not require the app
stopped; `migrate`, `backup`, and `restore` do.

Prerequisites and traps (Postgres role/CREATEDB, Python 3.12 binary,
PATH independence): `app/README.md` §2-3.

## Per-project adoption

```bash
workflow-app init --name <project-id> --location <path-to-project-root> --harness <claude|codex>
```

`init` registers the project and installs the static files for the
harness: Claude Code declare-set commands in `.claude/commands/`,
Codex declare-set skills in `.agents/skills/`, guard hooks, boot
instruction. Neither `install` nor `init` registers the MCP server —
do that from the board Settings page (one registration serves all
projects on the machine).

## Starting agents

Human-launched, via the declare set: `/control-plane`,
`/worker <slug>`, `/grill`, `/helper`, `/shutdown` (Claude Code
commands; Codex uses the matching skills). The agent reads its role
instructions from `workflow://instructions/<role>` and declares its
role with the app. Helper is human-declarable only (board/CLI pid
binding); `/helper` loads instructions, it does not grant the role.

## Updating an adopted project

Pull the repo, run the per-machine sequence above, then
`workflow-app drift-check --repair` in the project so installed
static files match the new package. Agents pick up new instructions
on fresh boot; granted tasks keep their form/version, ungranted
tasks adapt at boot.
