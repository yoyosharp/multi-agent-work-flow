"""Phase 7 tests: the guard engine, wake-check, harness adapters, and the
minimal bootstrap.

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 7 is only verified when they run.

Scratch rows use task/agent ids prefixed `test-phase7-` and are deleted in
finally blocks, so the dev DB is left clean (the audit trail is append-only
by design and keeps its rows).

The Codex live-spawn test exercises the adapter mechanics only: Codex is
installed here but cannot reach a model (no auth on this VM), so the
spawned process starts, emits thread.started, then retries the model
connection — is_alive / stop are verified on that live process, and no
model work is claimed. The Claude adapter is exercised with a fake `claude`
binary on PATH (the real binary is not installed here).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from workflow_app.adapters import (
    ClaudeAdapter,
    CodexAdapter,
    consume_spawn_notices,
    get_adapter,
)
from workflow_app.bootstrap import (
    BOOT_INSTRUCTION,
    BOOTSTRAP_DIR,
    drift_check,
    ensure_workflow_gitignore,
    install_static_resources,
    merge_claude_settings,
    register_mcp_global,
    repair_static_files,
)
from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.guard import (
    _normalize_claim_token,
    guard_check,
    load_policy,
    resolve_role,
)
from workflow_app.plane import create_task, spawn as spawn_tool
from workflow_app.roles import declare_role
from workflow_app.static_manifest import app_binary_path
from workflow_app.wake import wake_needed

PROJECT = "national-asset-income-db"
APP_DIR = Path(__file__).resolve().parents[1]
# The CLI binary lives next to the interpreter running the tests — derive
# it from sys.executable, not from a hardcoded venv path: the venv is at
# the repo root on the dev VM and at app/.venv on a README-layout install.
VENV_BIN = Path(app_binary_path())


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="no local Postgres")
requires_codex = pytest.mark.skipif(
    not shutil.which("codex")
    or bool(os.environ.get("CODEX_PERMISSION_PROFILE")),
    reason="no codex binary, or running inside a Codex sandbox that blocks "
           "nested codex exec",
)


def _ensure_project(engine, repo: str | None = None) -> None:
    engine.execute(
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )
    engine.execute(
        """INSERT INTO nodes (node_id) VALUES (%s)
           ON CONFLICT (node_id) DO NOTHING""",
        ("test-phase7-node",),
    )
    engine.execute(
        """INSERT INTO project_locations (project_id, node_id, repo, harness)
           VALUES (%s, %s, %s, 'test')
           ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo""",
        (PROJECT, "test-phase7-node", repo or str(APP_DIR)),
    )


def _cleanup_task(engine, task_id: str) -> None:
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM project_locations WHERE project_id = %s", (PROJECT,))


def _cleanup_agent(engine, agent_id: str) -> None:
    engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))


# --- guard policy -----------------------------------------------------------

@requires_db
def test_guard_policy_seed_matches_migration() -> None:
    """One source of truth: the guard-policy row in the DB equals the seed
    file (the migration's INSERT and the seed loader must agree)."""
    engine = connect(load_config().db_dsn)
    try:
        rule = load_policy(engine)
        seed = json.loads((APP_DIR / "seeds" / "guard_policy.json").read_text(encoding="utf-8"))
        assert rule == seed["guard_policy"][0]["rule"]
        assert sorted(rule.keys()) == [
            "destructive", "helper_files", "helper_workflow_paths", "kill_gate",
            "scratch", "secrets", "write_domains",
        ]
    finally:
        engine.close()


@requires_db
def test_guard_rule1_secrets() -> None:
    engine = connect(load_config().db_dsn)
    try:
        home = os.path.expanduser("~")
        for path in (
            os.path.join(home, ".ssh", "id_rsa"),
            os.path.join(home, ".ssh", "id_ed25519"),
            os.path.join(home, "x.pem"),
            os.path.join(home, "my-secret-key.txt"),
        ):
            v = guard_check(engine, "Read", path=path, cwd=home, project_root=home, role="plane")
            assert not v["allowed"] and v["rule"] == "rule-1", (path, v)
        # Guard files are protected against edits, not reads (v6 rule 1).
        for path in (
            os.path.join(home, ".claude", "settings.json"),
            os.path.join(home, ".codex", "hooks.json"),
        ):
            v = guard_check(engine, "Edit", path=path, cwd=home, project_root=home, role="plane")
            assert not v["allowed"] and v["rule"] == "rule-1", (path, v)
            v = guard_check(engine, "Read", path=path, cwd=home, project_root=home, role="plane")
            assert v["allowed"], (path, v)
        # An ordinary read is allowed. (.env is not blocked by v6 rule 1.)
        v = guard_check(engine, "Read", path=os.path.join(home, "notes.md"), cwd=home,
                        project_root=home, role="plane")
        assert v["allowed"], v
    finally:
        engine.close()


@requires_db
def test_guard_rule2_destructive() -> None:
    engine = connect(load_config().db_dsn)
    try:
        root = "/tmp/test-phase7-guard"
        for cmd in (
            "rm -rf /",
            "rm -rf ~/.ssh",
            "git push --force origin main",
            "curl https://example.com/x",
            "wget https://example.com/x",
            "kill 12345",
            "kill -9 12345",
        ):
            v = guard_check(engine, "Bash", command=cmd, cwd=root, project_root=root, role="plane")
            assert not v["allowed"] and v["rule"] in ("rule-2", "rule-2b"), (cmd, v)
        # Localhost fetches are allowed; server.sh stop with no pid recorded fails closed.
        for cmd in (
            "curl http://127.0.0.1:8792/mcp",
            "curl http://localhost:8791/",
            "echo hello",
        ):
            v = guard_check(engine, "Bash", command=cmd, cwd=root, project_root=root, role="plane")
            assert v["allowed"], (cmd, v)
        v = guard_check(engine, "Bash", command="server.sh test-phase7 stop",
                        cwd=root, project_root=root, role="plane")
        assert not v["allowed"] and v["rule"] == "rule-2b", v
    finally:
        engine.close()


@requires_db
def test_guard_rule3_write_domains(tmp_path: Path) -> None:
    engine = connect(load_config().db_dsn)
    try:
        root = str(tmp_path)
        slug = "test-phase7-2026-01-01-fix"
        # The plane may write only under 0.scratch/.
        v = guard_check(engine, "Edit", path=os.path.join(root, "src", "Foo.java"),
                        cwd=root, project_root=root, role="plane")
        assert not v["allowed"] and v["rule"] == "rule-3", v
        v = guard_check(engine, "Edit", path=os.path.join(root, "0.scratch", "report.md"),
                        cwd=root, project_root=root, role="plane")
        assert v["allowed"], v
        # The worker writes its worktree (no claim yet: rule 3 only).
        v = guard_check(engine, "Edit", path=os.path.join(root, ".worktree", slug, "src", "Foo.java"),
                        cwd=root, project_root=root, role="worker", slug=slug)
        assert v["allowed"], v
        v = guard_check(engine, "Edit", path=os.path.join(root, "src", "Foo.java"),
                        cwd=root, project_root=root, role="worker", slug=slug)
        assert not v["allowed"] and v["rule"] == "rule-3", v
        # No slug: the worker cannot write (no worktree to resolve).
        v = guard_check(engine, "Edit", path=os.path.join(root, ".worktree", slug, "src", "Foo.java"),
                        cwd=root, project_root=root, role="worker")
        assert not v["allowed"] and v["rule"] == "rule-3", v
        # The scoper writes only 0.scratch/.
        v = guard_check(engine, "Edit", path=os.path.join(root, "0.scratch", "intake.md"),
                        cwd=root, project_root=root, role="scoper")
        assert v["allowed"], v
        v = guard_check(engine, "Edit", path=os.path.join(root, "intake.md"),
                        cwd=root, project_root=root, role="scoper")
        assert not v["allowed"] and v["rule"] == "rule-3", v
        # The helper denylist: workflow files allowed, project code denied.
        v = guard_check(engine, "Edit", path=os.path.join(root, "docs", "workflow", "x.md"),
                        cwd=root, project_root=root, role="helper")
        assert v["allowed"], v
        v = guard_check(engine, "Edit", path=os.path.join(root, "src", "Foo.java"),
                        cwd=root, project_root=root, role="helper")
        assert not v["allowed"] and v["rule"] == "rule-3", v
        # Out-of-repo paths are outside the workflow's jurisdiction.
        v = guard_check(engine, "Edit", path="/tmp/other-project/src/Foo.java",
                        cwd=root, project_root=root, role="plane")
        assert v["allowed"], v
    finally:
        engine.close()


@requires_db
def test_guard_rule4_claim_tokens(tmp_path: Path) -> None:
    """A holding claim's tokens are the tighter bound on the worker's
    writes; with no tokens, the worktree is the bound."""
    engine = connect(load_config().db_dsn)
    task_id = "test-phase7-2026-01-01-fix"
    agent_id = "test-phase7-worker"
    root = str(tmp_path)
    try:
        _ensure_project(engine, repo=root)
        create_task(engine, "bugfix", "fix a bug", PROJECT, task_id=task_id)
        worktree = os.path.join(root, ".worktree", task_id)
        os.makedirs(os.path.join(worktree, "src"), exist_ok=True)
        # A holding claim with one token: only that file is writable.
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status)
               VALUES (%s, %s, %s, %s, 'EXECUTING')""",
            (task_id, agent_id, "impl", json.dumps(["src/Foo.java"])),
        )
        v = guard_check(engine, "Edit", path=os.path.join(worktree, "src", "Foo.java"),
                        cwd=root, project_root=root, role="worker", slug=task_id,
                        task_id=task_id, agent_id=agent_id)
        assert v["allowed"], v
        v = guard_check(engine, "Edit", path=os.path.join(worktree, "src", "Bar.java"),
                        cwd=root, project_root=root, role="worker", slug=task_id,
                        task_id=task_id, agent_id=agent_id)
        assert not v["allowed"] and v["rule"] == "rule-4", v
        # 0.scratch stays writable even with a tokened claim.
        v = guard_check(engine, "Edit", path=os.path.join(root, "0.scratch", "n.md"),
                        cwd=root, project_root=root, role="worker", slug=task_id,
                        task_id=task_id, agent_id=agent_id)
        assert v["allowed"], v
        # Another worker's tokens must never widen this worker's domain:
        # give this worker its own claim with a different token, and a write
        # to the other worker's file is denied by this worker's own tokens.
        engine.execute("DELETE FROM claims WHERE task_id = %s", (task_id,))
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status)
               VALUES (%s, %s, %s, %s, 'EXECUTING')""",
            (task_id, agent_id, "impl", json.dumps(["src/Bar.java"])),
        )
        v = guard_check(engine, "Edit", path=os.path.join(worktree, "src", "Foo.java"),
                        cwd=root, project_root=root, role="worker", slug=task_id,
                        task_id=task_id, agent_id=agent_id)
        assert not v["allowed"] and v["rule"] == "rule-4", v
        # A worker with no holding claim is bound by the worktree only
        # (rule 3) — rule 4 is best effort and does not apply.
        engine.execute("DELETE FROM claims WHERE task_id = %s", (task_id,))
        v = guard_check(engine, "Edit", path=os.path.join(worktree, "src", "Foo.java"),
                        cwd=root, project_root=root, role="worker", slug=task_id,
                        task_id=task_id, agent_id=agent_id)
        assert v["allowed"], v
    finally:
        _cleanup_task(engine, task_id)
        engine.close()


def test_normalize_claim_token() -> None:
    """Hand-spelled worktree prefixes normalise to worktree-relative;
    the worktree root itself does not narrow; hidden dirs survive."""
    names = {"2026-01-01-fix", "fix"}
    assert _normalize_claim_token(".worktree/fix/src/", names) == "src"
    assert _normalize_claim_token(".worktree/2026-01-01-fix/src/x.py", names) == "src/x.py"
    assert _normalize_claim_token("fix/src/", names) == "src"
    assert _normalize_claim_token(".worktree/fix", names) is None
    assert _normalize_claim_token(".worktree/fix/", names) is None
    assert _normalize_claim_token("src/auth/", names) == "src/auth"
    assert _normalize_claim_token("./src/", names) == "src"
    assert _normalize_claim_token(".hidden-dir/src/", names) == ".hidden-dir/src"
    assert _normalize_claim_token(".worktree\\fix\\src\\", names) == "src"
    assert _normalize_claim_token(".\\src\\x.py", names) == "src/x.py"
    assert _normalize_claim_token("task:2026-01-01-fix", names) is None
    assert _normalize_claim_token("impl", names) is None
    # Another task's worktree prefix is never stripped into this domain.
    assert _normalize_claim_token(".worktree/other/src/", names) == ".worktree/other/src"


@requires_db
def test_guard_rule4_worktree_prefixed_tokens(tmp_path: Path) -> None:
    """A claim token spelled with the worktree prefix scopes writes
    inside the worktree instead of denying all of them; a token naming
    the worktree root allows the whole worktree."""
    engine = connect(load_config().db_dsn)
    task_id = "test-phase7-2026-01-01-fix"
    agent_id = "test-phase7-worker"
    root = str(tmp_path)
    try:
        _ensure_project(engine, repo=root)
        create_task(engine, "bugfix", "fix a bug", PROJECT, task_id=task_id)
        worktree = os.path.join(root, ".worktree", task_id)
        os.makedirs(worktree, exist_ok=True)

        def check(tokens: list[str], rel: str) -> dict:
            engine.execute("DELETE FROM claims WHERE task_id = %s", (task_id,))
            engine.execute(
                """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status)
                   VALUES (%s, %s, %s, %s, 'EXECUTING')""",
                (task_id, agent_id, "impl", json.dumps(tokens)),
            )
            return guard_check(
                engine, "Edit", path=os.path.join(worktree, *rel.split("/")),
                cwd=root, project_root=root, role="worker", slug=task_id,
                task_id=task_id, agent_id=agent_id,
            )

        # Worktree-prefixed token: inside scope allowed, outside denied.
        v = check([f".worktree/{task_id}/src/"], "src/Foo.java")
        assert v["allowed"], v
        v = check([f".worktree/{task_id}/src/"], "other/Bar.java")
        assert not v["allowed"] and v["rule"] == "rule-4", v
        # Backslash spelling of the same prefix.
        v = check([f".worktree\\{task_id}\\src\\"], "src/Foo.java")
        assert v["allowed"], v
        v = check([f".worktree\\{task_id}\\src\\"], "other/Bar.java")
        assert not v["allowed"] and v["rule"] == "rule-4", v
        # Worktree dir-name prefix.
        v = check([f"{task_id}/src/"], "src/Foo.java")
        assert v["allowed"], v
        v = check([f"{task_id}/src/"], "other/Bar.java")
        assert not v["allowed"] and v["rule"] == "rule-4", v
        # Token naming the worktree root: whole worktree allowed.
        for root_token in (f".worktree/{task_id}/", f".worktree/{task_id}"):
            v = check([root_token], "anywhere/Deep.java")
            assert v["allowed"], v
        # Plain relative and ./-prefixed tokens unchanged.
        for token in ("src/", "./src/"):
            v = check([token], "src/Foo.java")
            assert v["allowed"], v
            v = check([token], "other/Bar.java")
            assert not v["allowed"] and v["rule"] == "rule-4", v
        # Hidden-dir token is not mangled by dot stripping.
        v = check([".hidden-dir/src/"], ".hidden-dir/src/Foo.java")
        assert v["allowed"], v
        v = check([".hidden-dir/src/"], "src/Foo.java")
        assert not v["allowed"] and v["rule"] == "rule-4", v
    finally:
        _cleanup_task(engine, task_id)
        engine.close()


@requires_db
def test_guard_role_derivation() -> None:
    """Role derivation: agents table by pid+harness -> env vars -> cwd
    derivation -> the plane default."""
    engine = connect(load_config().db_dsn)
    agent_id = "codex:12345"  # compose_agent_id(pid, harness) = "harness:pid"
    task_id = "test-phase7-2026-01-01-fix"
    try:
        _ensure_project(engine)
        create_task(engine, "bugfix", "fix a bug", PROJECT, task_id=task_id)
        # A registered agent by pid.
        declare_role(engine, "worker", task_id=task_id,
                     pid=12345, harness="codex", cmdline="codex exec")
        role, slug = resolve_role(engine, 12345, "codex")
        assert role == "worker" and slug == task_id, (role, slug)
        # Env vars (worker honored; helper is human-declarable only, so
        # env WORKFLOW_ROLE=helper is NOT honored — plane default).
        role, slug = resolve_role(engine, None, None, env_role="worker", env_slug=task_id)
        assert role == "worker" and slug == task_id, (role, slug)
        role, slug = resolve_role(engine, None, None, env_role="helper", env_slug="")
        assert role == "plane" and slug == "", (role, slug)
        # No pid, no env, no worktree: the plane default.
        role, slug = resolve_role(engine, None, None, cwd="/tmp")
        assert role == "plane", (role, slug)
    finally:
        _cleanup_task(engine, task_id)
        _cleanup_agent(engine, agent_id)
        engine.close()


# --- guard-check / wake-check CLI -------------------------------------------

@requires_db
def test_guard_check_cli(tmp_path: Path) -> None:
    root = str(tmp_path)
    home = os.path.expanduser("~")
    # A secret read is denied (exit 2).
    r = subprocess.run(
        [str(VENV_BIN), "guard-check", "--tool", "Read",
         "--path", os.path.join(home, ".ssh", "id_rsa"),
         "--cwd", root, "--project-root", root, "--role", "plane"],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 2, r.stdout + r.stderr
    assert json.loads(r.stdout)["rule"] == "rule-1"
    # An ordinary read is allowed (exit 0).
    r = subprocess.run(
        [str(VENV_BIN), "guard-check", "--tool", "Read",
         "--path", os.path.join(root, "notes.md"),
         "--cwd", root, "--project-root", root, "--role", "plane"],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    # Fail closed: an unreachable DB denies.
    env = dict(os.environ, WORKFLOW_DB_DSN="postgresql://workflow@localhost:1/workflow")
    r = subprocess.run(
        [str(VENV_BIN), "guard-check", "--tool", "Read",
         "--path", os.path.join(root, "notes.md"),
         "--cwd", root, "--project-root", root, "--role", "plane"],
        capture_output=True, text=True, timeout=30, env=env,
    )
    assert r.returncode == 2, r.stdout + r.stderr


@requires_db
def test_guard_check_stdin_payload_preserves_embedded_quotes(tmp_path: Path) -> None:
    root = str(tmp_path)
    commands = [
        'python -c "entity=\'guard\'; print(entity)"',
        'Get-CimInstance Win32_Process -Filter "ProcessId=$p"',
        'rg -n "a|b" .',
        '"{0} {1}" -f $a, $b',
    ]
    for command in commands:
        payload = json.dumps({
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": root,
        })
        r = subprocess.run(
            [str(VENV_BIN), "guard-check", "--stdin", "--tool", "Bash",
             "--role", "plane"],
            input=payload, capture_output=True, text=True, timeout=30,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert json.loads(r.stdout)["allowed"] is True

    payload = json.dumps({
        "tool_name": "Read",
        "tool_input": {"file_path": os.path.join(os.path.expanduser("~"), ".ssh", "id_rsa")},
        "cwd": root,
    })
    r = subprocess.run(
        [str(VENV_BIN), "guard-check", "--stdin", "--tool", "Read",
         "--role", "plane"],
        input=payload, capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 2, r.stdout + r.stderr
    assert json.loads(r.stdout)["rule"] == "rule-1"

    r = subprocess.run(
        [str(VENV_BIN), "guard-check", "--stdin", "--tool", "Bash",
         "--role", "plane"],
        input="{bad", capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 2, r.stdout + r.stderr
    assert "invalid hook input" in json.loads(r.stdout)["reason"]


@requires_db
def test_wake_check() -> None:
    engine = connect(load_config().db_dsn)
    task_id = "test-phase7-2026-01-01-fix"
    try:
        _ensure_project(engine)
        create_task(engine, "bugfix", "fix a bug", PROJECT, task_id=task_id)
        # Nothing pending: no wake.
        assert not wake_needed(engine, "worker", task_id)["needed"]
        assert not wake_needed(engine, "plane")["needed"]
        # A pending spawn notice for the worker: wake.
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body)
               VALUES (%s, 'worker', 'spawn', '{}')""", (task_id,))
        v = wake_needed(engine, "worker", task_id)
        assert v["needed"] and "notice" in v["reasons"][0], v
        # A notice for this task does not wake a different task's worker.
        other_id = "test-phase7-2026-01-02-fix"
        create_task(engine, "bugfix", "fix another bug", PROJECT, task_id=other_id)
        assert not wake_needed(engine, "worker", other_id)["needed"]
        # (An unresolvable task id falls back to the role-wide count — a
        # conservative wake — so the "another task" check needs a real task.)
        # A HELD inbox entry for the plane: wake.
        engine.execute(
            """INSERT INTO inbox (task_id, sender, recipient_role, message_type, body, status)
               VALUES (%s, 'worker', 'plane', 'answer', '{}', 'HELD')""", (task_id,))
        assert wake_needed(engine, "plane")["needed"]
        # An EXECUTING claim on the task: wake the worker.
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status)
               VALUES (%s, 'test-phase7-worker', 'impl', '[]', 'EXECUTING')""",
            (task_id,))
        assert wake_needed(engine, "worker", task_id)["needed"]
    finally:
        _cleanup_task(engine, task_id)
        _cleanup_task(engine, "test-phase7-2026-01-02-fix")
        engine.close()


@requires_db
def test_wake_check_cli() -> None:
    # Nothing pending: the wake is blocked (exit 2).
    r = subprocess.run(
        [str(VENV_BIN), "wake-check", "--role", "plane"],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 2, r.stdout + r.stderr
    assert json.loads(r.stdout)["needed"] is False
    # An unreachable DB lets the wake through (exit 0) — the agent wakes
    # and checks health instead of trusting a stale answer.
    env = dict(os.environ, WORKFLOW_DB_DSN="postgresql://workflow@localhost:1/workflow")
    r = subprocess.run(
        [str(VENV_BIN), "wake-check", "--role", "plane"],
        capture_output=True, text=True, timeout=30, env=env,
    )
    assert r.returncode == 0, r.stdout + r.stderr


# --- adapters ---------------------------------------------------------------

def test_get_adapter() -> None:
    assert isinstance(get_adapter("codex"), CodexAdapter)
    assert isinstance(get_adapter("claude"), ClaudeAdapter)
    with pytest.raises(ValueError):
        get_adapter("gemini")


@requires_db
@requires_codex
def test_codex_adapter_live_mechanics(tmp_path: Path) -> None:
    """The Codex adapter's mechanics against the real `codex` binary:
    spawn starts, emits thread.started, the adapter captures the thread id,
    is_alive is true, stop kills it. No model work is expected (Codex cannot
    reach a model on this VM — it retries the connection)."""
    engine = connect(load_config().db_dsn)
    task_id = "test-phase7-2026-01-01-fix"
    root = str(tmp_path)
    adapter = CodexAdapter()
    try:
        _ensure_project(engine, repo=root)
        created = create_task(engine, "bugfix", "fix a bug", PROJECT, task_id=task_id)
        worktree = os.path.join(root, ".worktree", task_id)
        os.makedirs(worktree, exist_ok=True)
        spawn_tool(engine, "worker", task_id, "impl")
        spawned = consume_spawn_notices(engine, "codex", str(tmp_path / "spawns"))
        assert len(spawned) == 1 and spawned[0]["spawned"], spawned
        pid = spawned[0]["pid"]
        session_id = spawned[0]["session_id"]
        assert pid, spawned
        # The process is alive (it is retrying the model connection).
        deadline = time.time() + 10
        alive = False
        while time.time() < deadline:
            if adapter.is_alive(pid):
                alive = True
                break
            time.sleep(0.5)
        assert alive, "the spawned codex process is not alive"
        assert adapter.stop(pid)
        assert not adapter.is_alive(pid)
    finally:
        _cleanup_task(engine, task_id)
        engine.close()


def test_claude_adapter_with_fake_binary(tmp_path: Path, monkeypatch) -> None:
    """The Claude adapter's mechanics against a fake `claude` binary on
    PATH: it parses the init event's session id, reports alive, and stop
    kills the process. The real binary is not installed here."""
    if os.name == "nt":
        fake = tmp_path / "claude.cmd"
        fake.write_text(
            "@echo off\r\n"
            "echo {\"type\": \"system\", \"subtype\": \"init\", \"session_id\": \"fake-123\"}\r\n"
            "ping -n 61 127.0.0.1 >nul\r\n",
            encoding="utf-8",
        )
    else:
        fake = tmp_path / "claude"
        fake.write_text(
            "#!/usr/bin/env bash\n"
            "printf '{\"type\": \"system\", \"subtype\": \"init\", \"session_id\": \"fake-123\"}\\n'\n"
            "sleep 60\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    adapter = ClaudeAdapter()
    result = adapter.spawn("worker", "test-phase7-task", "impl", "do the work",
                           cwd=str(tmp_path), log_dir=str(tmp_path / "logs"))
    rejoined = None
    try:
        assert result.session_id == "fake-123", result
        assert adapter.is_alive(result.pid)
        rejoined = adapter.rejoin(result.session_id, "continue", cwd=str(tmp_path),
                                  log_dir=str(tmp_path / "logs"))
        assert rejoined.session_id == "fake-123", rejoined
        # Poll: right after Popen the child may not have exec'd yet, so its
        # cmdline is transiently the parent's and is_alive reads False.
        deadline = time.time() + 5
        while time.time() < deadline and not adapter.is_alive(rejoined.pid):
            time.sleep(0.1)
        assert adapter.is_alive(rejoined.pid)
    finally:
        assert adapter.stop(result.pid)
        assert not adapter.is_alive(result.pid)
        if rejoined is not None:
            assert adapter.stop(rejoined.pid)
            assert not adapter.is_alive(rejoined.pid)


# --- bootstrap --------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="POSIX shell hooks are not used on Windows")
def test_agent_cmd_matcher_parity() -> None:
    """The shell is_agent_cmd (in the shipped hook scripts) and the Python
    _is_agent_cmd (guard.py) must agree on every command line — the hook
    finds the agent pid with one, the CLI with the other."""
    from workflow_app.guard import _is_agent_cmd

    cases = [
        ("claude", True),
        ("claude --print", True),
        ("/usr/bin/claude", True),
        ("codex exec --json", True),
        ("/home/x/codex", True),
        ("bash /usr/bin/claude", True),
        ("node /usr/lib/node_modules/claude", True),
        ("sh codex", True),
        ("python3 -m pytest", False),
        ("vim file.txt", False),
        ("bash", False),
        ("", False),
        ("claude-code", False),
        ("mycodex", False),
    ]
    # Extract is_agent_cmd from the shipped Claude hook script and run it.
    script = (BOOTSTRAP_DIR / "hooks" / "domain-guard.sh").read_text(encoding="utf-8")
    start = script.index("is_agent_cmd() {")
    end = script.index("\n}\n", start) + 3
    func = script[start:end]
    # The other two hook scripts must carry the same function.
    for rel in ("hooks/domain-guard-codex.sh", "hooks/wake-gate.sh"):
        other = (BOOTSTRAP_DIR / rel).read_text(encoding="utf-8")
        assert func in other, f"is_agent_cmd drifted in {rel}"
    runner = (
        func
        + "\n"
        + "\n".join(
            f'is_agent_cmd {json.dumps(cmd)} && echo 1 || echo 0' for cmd, _ in cases
        )
        + "\n"
    )
    r = subprocess.run(["bash", "-c", runner], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    shell_results = [line == "1" for line in r.stdout.splitlines()]
    assert len(shell_results) == len(cases), r.stdout
    for (cmd, expected), shell in zip(cases, shell_results):
        assert shell == expected, (cmd, shell)
        assert _is_agent_cmd(cmd) == expected, (cmd, _is_agent_cmd(cmd))


def test_boot_instruction_matches_shipped_file() -> None:
    shipped = (BOOTSTRAP_DIR / "boot-instruction.md").read_text(encoding="utf-8").strip()
    assert BOOT_INSTRUCTION == shipped
    assert "workflow" in BOOT_INSTRUCTION and "declare_role" in BOOT_INSTRUCTION


def test_bootstrap_files_exist_and_hooks_executable() -> None:
    for rel in (
        "boot-instruction.md",
        "claude/mcp.json",
        "codex/skills/control-plane/SKILL.md",
        "codex/skills/worker/SKILL.md",
        "codex/skills/grill/SKILL.md",
        "codex/skills/helper/SKILL.md",
        "codex/skills/shutdown/SKILL.md",
        "codex/mcp-servers.toml",
        "codex/hooks.json",
        "hooks/domain-guard.sh",
        "hooks/domain-guard-codex.sh",
        "hooks/wake-gate.sh",
    ):
        p = BOOTSTRAP_DIR / rel
        assert p.is_file(), rel
    for rel in ("hooks/domain-guard.sh", "hooks/domain-guard-codex.sh", "hooks/wake-gate.sh"):
        assert os.access(BOOTSTRAP_DIR / rel, os.X_OK), rel
    # The shipped configs parse.
    json.loads((BOOTSTRAP_DIR / "claude" / "mcp.json").read_text(encoding="utf-8"))
    json.loads((BOOTSTRAP_DIR / "codex" / "hooks.json").read_text(encoding="utf-8"))


def test_bootstrap_install_and_drift(tmp_path: Path, monkeypatch) -> None:
    """The static install is project-scoped: every file lands under the
    project dir, nothing under HOME, and drift-check covers the hook
    scripts plus the merged hook settings entries. The MCP registration
    is global (register_mcp_global writes into the harness's global
    config under HOME), never into the project dir."""
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for harness in ("claude", "codex"):
        installed = install_static_resources(harness, str(project))
        assert installed, harness
        # Nothing under HOME from the static install.
        assert not (home / ".claude").exists(), harness
        assert not (home / ".codex").exists(), harness
        if harness == "claude":
            assert not (home / ".claude.json").exists(), harness
        else:
            assert not (home / ".codex" / "config.toml").exists(), harness
        # No MCP registration in the project dir — that is global.
        assert not (project / ".mcp.json").exists(), harness
        # The merged configs carry the hook entries (not the MCP entry).
        if harness == "claude":
            settings = json.loads(
                (project / ".claude" / "settings.json").read_text(encoding="utf-8")
            )
            assert "PreToolUse" in settings["hooks"] and "UserPromptSubmit" in settings["hooks"]
            assert (project / ".claude" / "hooks" / "domain-guard.sh").exists()
            assert (project / ".claude" / "hooks" / "wake-gate.sh").exists()
            assert (project / ".workflow" / "boot-instruction.md").exists()
        else:
            config = (project / ".codex" / "config.toml").read_text(encoding="utf-8")
            assert "[mcp_servers.workflow]" not in config
            assert "hooks = true" in config
            hooks = json.loads((project / ".codex" / "hooks.json").read_text(encoding="utf-8"))
            assert hooks["hooks"]["PreToolUse"]
            assert (project / ".codex" / "hooks" / "domain-guard.sh").exists()
            assert (project / ".agents" / "skills" / "worker" / "SKILL.md").exists()
            assert (project / ".workflow" / "boot-instruction.md").exists()
        result = drift_check(harness, str(project))
        assert not result["drifted"] and not result["missing"], result
        # The MCP registration is global: register_mcp_global writes it
        # into the harness's global config under HOME.
        mcp_note = register_mcp_global(harness)
        if harness == "claude":
            mcp = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
            # Absolute binary path, never the bare name (no PATH dependence).
            assert mcp["mcpServers"]["workflow"]["command"] == str(VENV_BIN.resolve())
        else:
            config = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
            assert "[mcp_servers.workflow]" in config
        assert "workflow" in mcp_note
        # Drift: modify one installed file.
        from workflow_app.bootstrap import installed_locations

        victim = Path(next(iter(installed_locations(harness, str(project)).values())))
        victim.write_text(victim.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
        result = drift_check(harness, str(project))
        assert result["drifted"] and str(victim) in result["drifted"], result
        victim.write_text(victim.read_text(encoding="utf-8").replace("\n# drift\n", ""), encoding="utf-8")
        # Missing: delete one installed file.
        victim.unlink()
        result = drift_check(harness, str(project))
        assert result["missing"] and str(victim) in result["missing"], result
        repair_static_files(harness, str(project))  # repair
        result = drift_check(harness, str(project))
        assert not result["drifted"] and not result["missing"], result
        # Refusals, never a global fallback: unknown harness, missing dir.
        with pytest.raises(ValueError, match="no bootstrap layout"):
            install_static_resources("gemini", str(project))
        with pytest.raises(ValueError, match="does not exist"):
            install_static_resources(harness, str(tmp_path / "no-such-project"))
        with pytest.raises(ValueError, match="no bootstrap layout"):
            register_mcp_global("gemini")


def test_workflow_gitignore(tmp_path: Path) -> None:
    """The `.workflow/` folder git-ignores itself from the inside (v7.0.2):
    `.workflow/.gitignore` holds the pair `*` / `!.gitignore`. The
    project's root `.gitignore` is never created or modified. A second
    call is idempotent; different contents are overwritten (the folder's
    ignore rules are the app's, not the user's); a write failure is
    best-effort — the install still succeeds and reports the warning."""
    project = tmp_path / "project"
    project.mkdir()
    gitignore = project / ".workflow" / ".gitignore"
    # The install creates it with the two lines; the root .gitignore is untouched.
    installed = install_static_resources("claude", str(project))
    assert gitignore.read_text(encoding="utf-8") == "*\n!.gitignore\n"
    assert any(".workflow/.gitignore" in item for item in installed), installed
    assert not (project / ".gitignore").exists()
    # Idempotent: a second install leaves the file alone.
    before = gitignore.read_bytes()
    installed = install_static_resources("claude", str(project))
    assert gitignore.read_bytes() == before
    assert any("already git-ignored" in item for item in installed), installed
    # Different contents are overwritten with the two lines.
    gitignore.write_text("# user note\n*.log\n", encoding="utf-8")
    assert "created .workflow/.gitignore" in ensure_workflow_gitignore(str(project))
    assert gitignore.read_text(encoding="utf-8") == "*\n!.gitignore\n"
    # Write failure is best-effort: the install still succeeds and reports
    # the warning (a directory in the file's place — root bypasses
    # read-only bits, so this is the deterministic failure).
    gitignore.unlink()
    gitignore.mkdir()
    installed = install_static_resources("claude", str(project))
    assert any("WARNING" in item and ".workflow/.gitignore" in item for item in installed), installed
    assert (project / ".workflow" / "boot-instruction.md").exists()
    assert (project / ".claude" / "hooks" / "domain-guard.sh").exists()


def test_merge_claude_settings(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"theme": "dark", "hooks": {}}), encoding="utf-8")
    merge_claude_settings(str(settings), "/home/x/.claude/hooks")
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"  # the rest of the file is preserved
    assert set(data["hooks"].keys()) == {"PreToolUse", "UserPromptSubmit"}, data["hooks"]
    # Idempotent: merging again does not duplicate the entries.
    merge_claude_settings(str(settings), "/home/x/.claude/hooks")
    data2 = json.loads(settings.read_text(encoding="utf-8"))
    assert data2 == data


@requires_db
def test_drift_check_cli(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    env = dict(os.environ, HOME=str(home))
    install_static_resources("codex", str(project))
    r = subprocess.run([str(VENV_BIN), "drift-check", "--harness", "codex",
                        "--project-dir", str(project)],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    # Drift it (wipe the merged hooks entry), then the CLI exits 1.
    (project / ".codex" / "hooks.json").write_text("{}\n", encoding="utf-8")
    r = subprocess.run([str(VENV_BIN), "drift-check", "--harness", "codex",
                        "--project-dir", str(project)],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    # --repair restores it, and the CLI is clean again.
    r = subprocess.run([str(VENV_BIN), "drift-check", "--harness", "codex",
                        "--project-dir", str(project), "--repair"],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([str(VENV_BIN), "drift-check", "--harness", "codex",
                        "--project-dir", str(project)],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
