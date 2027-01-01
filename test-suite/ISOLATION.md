# Isolation rules (live node safe)

Separate database + separate daemon/BFF + separate clone. Separate
project in the same DB is NOT isolation: daemon jobs (stale marking,
spawn consume, wake, version gate, seeds) are DB-global.

Harness guarantees, asserted before any case runs:
1. Scratch DB only: name contains test/scratch/selftest, else refuse.
   Embedded pgserver DB is disposable by construction.
2. Isolated env for every subprocess: `WORKFLOW_DOTENV_PATH` (temp),
   `WORKFLOW_RUN_DIR` (temp, own node_id), ephemeral board/MCP ports,
   db_* parts popped so a real `.env` cannot override the scratch DSN.
3. Fixture project only; pre-flight: project list contains no real
   project, node_id != any pre-existing run-dir node_id.
4. Global MCP registration (`~/.claude.json`, `~/.codex/config.toml`)
   is never read or written by this suite.
5. Teardown kills subprocesses and drops the scratch DB.
