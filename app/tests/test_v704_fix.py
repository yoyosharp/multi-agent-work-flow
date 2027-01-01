"""v7.0.4 fix tests: selftest env isolation, human-declarable helper,
declare-set commands, PATH-independent MCP registration and hooks.

Needs a live Postgres for the DB tests; skipped when unreachable.
Scratch rows use the `test-fix-` prefix and are deleted in finally
blocks.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from workflow_app import bootstrap
from workflow_app.board import BoardHandler
from workflow_app.config import Config, load_config
from workflow_app.db import connect, now_epoch
from workflow_app.guard import guard_check, resolve_role
from workflow_app.roles import (
    RoleError,
    bind_helper,
    declare_role,
    list_helper_bindings,
    register_agent,
    unbind_helper,
)
from workflow_app.static_manifest import app_binary_path

PROJECT = "test-fix-project"
APP_DIR = Path(__file__).resolve().parents[1]
BOARD_PORT = 18794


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


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )
    yield eng
    eng.execute("DELETE FROM agents WHERE pid >= 777000 AND pid < 778000")
    eng.close()


def _fake_agent(tmp_path: Path, name: str = "claude") -> subprocess.Popen:
    """A live process whose cmdline is an agent CLI (sleep or a copied python)."""
    from workflow_app.roles import is_agent_cmd, proc_cmdline

    if os.name == "nt":
        link = tmp_path / f"{name}.exe"
        base_prefix = Path(sys.base_prefix)
        if not link.exists():
            shutil.copy2(base_prefix / "python.exe", link)
        env = dict(os.environ, PYTHONHOME=str(base_prefix))
        env["PATH"] = str(base_prefix) + os.pathsep + env.get("PATH", "")
        env.pop("__PYVENV_LAUNCHER__", None)
        proc = subprocess.Popen(
            [str(link), "-c", "import time; time.sleep(60)"], env=env
        )
    else:
        link = tmp_path / name
        if not link.exists():
            link.symlink_to(shutil.which("sleep") or "/bin/sleep")
        proc = subprocess.Popen([str(link), "60"])
    # Wait for exec: immediately after fork the cmdline is still the
    # parent's image, which is not an agent cmd.
    for _ in range(100):
        if is_agent_cmd(proc_cmdline(proc.pid)):
            break
        time.sleep(0.05)
    return proc


# --- 1. selftest env isolation ---------------------------------------------

def _pytest_collect(env_extra: dict[str, str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    cleared = {
        "db_url", "db_username", "db_password", "workflow_db_dsn",
        "workflow_allow_real_db_tests", "workflow_dotenv_path",
    }
    for key in list(env):
        if key.lower() in cleared:
            env.pop(key, None)
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_phase0.py",
         "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=str(APP_DIR), env=env, capture_output=True, text=True, timeout=120,
    )


def test_bare_pytest_with_real_dotenv_refuses(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "db_url=localhost:5432/workflow\n"
        "db_username=workflow\n"
        "db_password=whatever\n",
        encoding="utf-8",
    )
    # Even with a scratch WORKFLOW_DB_DSN, the parts override it — refuse.
    r = _pytest_collect({
        "WORKFLOW_DOTENV_PATH": str(dotenv),
        "WORKFLOW_DB_DSN": "postgresql://workflow@localhost:5432/workflow_selftest",
    })
    assert r.returncode != 0
    assert "refusing to run the test suite" in (r.stdout + r.stderr)


def test_bare_pytest_with_env_parts_refuses() -> None:
    r = _pytest_collect({
        "WORKFLOW_DOTENV_PATH": "/nonexistent/workflow-selftest.env",
        "db_url": "localhost:5432/workflow",
        "db_username": "workflow",
        "db_password": "whatever",
    })
    assert r.returncode != 0
    assert "refusing to run the test suite" in (r.stdout + r.stderr)


def test_pytest_scratch_and_allow_flag_pass_collection(tmp_path: Path) -> None:
    # The selftest shape: scratch DSN, parts popped, absent dotenv.
    r = _pytest_collect({
        "WORKFLOW_DOTENV_PATH": "/nonexistent/workflow-selftest.env",
        "WORKFLOW_DB_DSN": "postgresql://workflow@localhost:5432/workflow_selftest",
    })
    assert r.returncode == 0, r.stdout + r.stderr
    # The explicit operator override.
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "db_url=localhost:5432/workflow\ndb_username=workflow\n",
        encoding="utf-8",
    )
    r = _pytest_collect({
        "WORKFLOW_DOTENV_PATH": str(dotenv),
        "WORKFLOW_ALLOW_REAL_DB_TESTS": "1",
    })
    assert r.returncode == 0, r.stdout + r.stderr


# --- 2. human-declarable helper --------------------------------------------

@requires_db
def test_agent_cannot_self_declare_helper(engine) -> None:
    with pytest.raises(RoleError, match="human-declarable only"):
        declare_role(engine, "helper", pid=777001, harness="claude",
                     project_id=PROJECT)
    with pytest.raises(RoleError, match="human-declarable only"):
        register_agent(engine, pid=777001, harness="claude", role="helper",
                       project_id=PROJECT)
    # Other roles still declare normally.
    row = declare_role(engine, "scoper", pid=777001, harness="claude",
                       project_id=PROJECT)
    assert row["role"] == "scoper"


@requires_db
def test_human_bind_unbind_helper_lifecycle(engine, tmp_path: Path) -> None:
    proc = _fake_agent(tmp_path)
    try:
        row = bind_helper(engine, proc.pid, "claude", PROJECT)
        assert row["role"] == "helper"
        assert row["bound_by"] == "human"
        assert row["process_start_time"] is not None
        assert resolve_role(engine, proc.pid, "claude")[0] == "helper"
        # Exempt from heartbeat freshness: age the heartbeat far past
        # stale_after — the binding still governs.
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
            (now_epoch() - 86400, row["agent_id"]),
        )
        assert resolve_role(engine, proc.pid, "claude")[0] == "helper"
        # The grant is human-owned: declare/register for the bound pid
        # are refused, any role.
        with pytest.raises(RoleError, match="bound as helper"):
            declare_role(engine, "plane", pid=proc.pid, harness="claude",
                         project_id=PROJECT)
        with pytest.raises(RoleError, match="bound as helper"):
            register_agent(engine, pid=proc.pid, harness="claude",
                           role="worker", project_id=PROJECT)
        assert [b["pid"] for b in list_helper_bindings(engine)
                if b["pid"] == proc.pid and b["live"]]
        # Unbind: falls back to the plane default, declare works again.
        result = unbind_helper(engine, proc.pid, "claude")
        assert result["unbound"] == [row["agent_id"]]
        assert resolve_role(engine, proc.pid, "claude")[0] == "plane"
        declared = declare_role(engine, "plane", pid=proc.pid,
                                harness="claude", project_id=PROJECT)
        assert declared["role"] == "plane"
        engine.execute("DELETE FROM agents WHERE agent_id = %s",
                       (declared["agent_id"],))
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@requires_db
def test_bind_refuses_non_agent_and_dead_pid(engine, tmp_path: Path) -> None:
    if os.name == "nt":
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
    else:
        proc = subprocess.Popen([shutil.which("sleep") or "/bin/sleep", "60"])
    try:
        with pytest.raises(RoleError, match="not an agent CLI"):
            bind_helper(engine, proc.pid, "claude", PROJECT)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    with pytest.raises(RoleError, match="not alive"):
        bind_helper(engine, 777999, "claude", PROJECT)


@requires_db
def test_dead_binding_does_not_govern_or_block(engine, tmp_path: Path) -> None:
    """Pid reuse: the recorded start time no longer matches the process,
    so the binding neither governs nor blocks a fresh declaration."""
    proc = _fake_agent(tmp_path)
    try:
        row = bind_helper(engine, proc.pid, "claude", PROJECT)
        engine.execute(
            "UPDATE agents SET process_start_time = process_start_time + 1 "
            "WHERE agent_id = %s",
            (row["agent_id"],),
        )
        assert resolve_role(engine, proc.pid, "claude")[0] == "plane"
        declared = declare_role(engine, "plane", pid=proc.pid,
                                harness="claude", project_id=PROJECT)
        assert declared["role"] == "plane"
        engine.execute("DELETE FROM agents WHERE agent_id = %s",
                       (declared["agent_id"],))
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@requires_db
def test_unbound_helper_row_never_governs(engine, tmp_path: Path) -> None:
    proc = _fake_agent(tmp_path)
    try:
        engine.execute(
            """INSERT INTO agents (agent_id, pid, harness, role, project_id,
                                   last_heartbeat, registered_at)
               VALUES (%s, %s, 'claude', 'helper', %s, %s, %s)""",
            (f"claude:{proc.pid}", proc.pid, PROJECT, now_epoch(), now_epoch()),
        )
        assert resolve_role(engine, proc.pid, "claude")[0] == "plane"
        engine.execute("DELETE FROM agents WHERE pid = %s", (proc.pid,))
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@requires_db
def test_stale_row_role_not_inherited(engine) -> None:
    row = declare_role(engine, "worker", pid=777002, harness="claude",
                       project_id=PROJECT)
    assert resolve_role(engine, 777002, "claude")[0] == "worker"
    # Age the heartbeat past stale_after (default 30 min): pid reuse must
    # not inherit the dead worker's role.
    engine.execute(
        "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
        (now_epoch() - 31 * 60, row["agent_id"]),
    )
    assert resolve_role(engine, 777002, "claude")[0] == "plane"


@requires_db
def test_helper_denylist(engine, tmp_path: Path) -> None:
    root = str(tmp_path)
    allowed = [
        ".claude/settings.json",
        ".claude/hooks/domain-guard.sh",
        ".claude/commands/helper.md",
        ".workflow/boot-instruction.md",
        ".history/_bin/api-config.env",
        ".codex/hooks.json",
        "docs/workflow/notes.md",
        "MEMORY.md",
        "settings.local.json",
        "0.scratch/report.md",
    ]
    for rel in allowed:
        v = guard_check(engine, "Edit", path=os.path.join(root, rel),
                        cwd=root, project_root=root, role="helper")
        assert v["allowed"], (rel, v)
    denied = [
        "src/Foo.java",
        "docs/guide.md",
        "README.md",
        "CLAUDE.md",
        "pom.xml",
    ]
    for rel in denied:
        v = guard_check(engine, "Edit", path=os.path.join(root, rel),
                        cwd=root, project_root=root, role="helper")
        assert not v["allowed"] and v["rule"] == "rule-3", (rel, v)
    # Universal rules still apply to helper.
    home = os.path.expanduser("~")
    v = guard_check(engine, "Read", path=os.path.join(home, ".ssh", "id_rsa"),
                    cwd=root, project_root=root, role="helper")
    assert not v["allowed"] and v["rule"] == "rule-1", v
    v = guard_check(engine, "Edit", path=os.path.join(root, "key.pem"),
                    cwd=root, project_root=root, role="helper")
    assert not v["allowed"] and v["rule"] == "rule-1", v
    for cmd in ("rm -rf /tmp/x", "git push --force origin main",
                "curl https://example.com/x", "kill 12345"):
        v = guard_check(engine, "Bash", command=cmd, cwd=root,
                        project_root=root, role="helper")
        assert not v["allowed"], (cmd, v)
    # The plane is still blocked from guard files (exemption is helper-only).
    v = guard_check(engine, "Edit",
                    path=os.path.join(root, ".claude", "settings.json"),
                    cwd=root, project_root=root, role="plane")
    assert not v["allowed"] and v["rule"] == "rule-1", v


# --- 3. declare-set commands + project resolution --------------------------

def test_commands_installed_and_drift_repair_delivers(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    bootstrap.install_static_resources("claude", str(project))
    for name in ("control-plane", "worker", "grill", "helper", "shutdown"):
        assert (project / ".claude" / "commands" / f"{name}.md").is_file(), name
    plane_cmd = (project / ".claude" / "commands" / "control-plane.md").read_text(
        encoding="utf-8")
    assert "workflow://instructions/plane" in plane_cmd
    assert "declare_role" in plane_cmd and "ON_STALE" in plane_cmd
    helper_cmd = (project / ".claude" / "commands" / "helper.md").read_text(
        encoding="utf-8")
    assert "bind-helper" in helper_cmd
    assert "Do NOT call `declare_role`" in helper_cmd
    # Identical bodies in every project: no project_id baked in.
    assert PROJECT not in plane_cmd

    # An existing (pre-fix) project: hooks + boot instruction installed,
    # no commands, installed manifest without them. Drift repair delivers.
    old = tmp_path / "old-project"
    old.mkdir()
    bootstrap.install_static_resources("claude", str(old))
    for name in ("control-plane", "worker", "grill", "helper", "shutdown"):
        (old / ".claude" / "commands" / f"{name}.md").unlink()
    manifest_path = old / ".workflow" / "static-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"] = [f for f in manifest["files"]
                         if "/commands/" not in f["dest"]]
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n",
                             encoding="utf-8")
    result = bootstrap.drift_check("claude", str(old))
    assert len(result["missing"]) == 5, result
    bootstrap.repair_static_files("claude", str(old))
    for name in ("control-plane", "worker", "grill", "helper", "shutdown"):
        assert (old / ".claude" / "commands" / f"{name}.md").is_file(), name
    result = bootstrap.drift_check("claude", str(old))
    assert not result["drifted"] and not result["missing"], result


def test_codex_install_has_skills_and_drift_repair_delivers(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    project = tmp_path / "project"
    project.mkdir()
    bootstrap.install_static_resources("codex", str(project))
    # Codex installs repo-scoped skills under .agents/skills, project-scoped only.
    assert not (project / ".claude").exists()
    assert not (project / ".codex" / "commands").exists()
    assert not (home / ".codex").exists()
    for name in ("control-plane", "worker", "grill", "helper", "shutdown"):
        skill = project / ".agents" / "skills" / name / "SKILL.md"
        assert skill.is_file(), name
        text = skill.read_text(encoding="utf-8")
        assert f"name: {name}" in text
        assert "workflow://instructions/" in text
    plane_cmd = (project / ".agents" / "skills" / "control-plane" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "harness `codex`" in plane_cmd and "the `codex`" in plane_cmd
    assert "harness: claude" not in plane_cmd
    helper_cmd = (project / ".agents" / "skills" / "helper" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "--harness codex" in helper_cmd

    # Missing Codex skills are drift, and repair restores them.
    victim = project / ".agents" / "skills" / "worker" / "SKILL.md"
    victim.unlink()
    result = bootstrap.drift_check("codex", str(project))
    assert str(victim) in result["missing"], result
    bootstrap.repair_static_files("codex", str(project))
    assert victim.is_file()
    result = bootstrap.drift_check("codex", str(project))
    assert not result["drifted"] and not result["missing"], result


@requires_db
def test_project_resolved_from_cwd(engine, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    engine.execute(
        "INSERT INTO nodes (node_id) VALUES ('test-fix-node') "
        "ON CONFLICT (node_id) DO NOTHING")
    engine.execute(
        """INSERT INTO project_locations (project_id, node_id, repo, harness)
           VALUES (%s, 'test-fix-node', %s, 'claude')
           ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo""",
        (PROJECT, str(repo)),
    )
    try:
        row = declare_role(engine, "plane", pid=777003, harness="claude",
                           cwd=str(repo / "sub"))
        assert row["project_id"] == PROJECT
        with pytest.raises(RoleError, match="no registered project repo"):
            declare_role(engine, "plane", pid=777004, harness="claude",
                         cwd=str(tmp_path / "elsewhere"))
    finally:
        engine.execute(
            "DELETE FROM project_locations WHERE project_id = %s", (PROJECT,))
        engine.execute("DELETE FROM nodes WHERE node_id = 'test-fix-node'")


# --- 4. PATH-independent registration + hooks ------------------------------

def test_mcp_registration_absolute_and_updates_bare(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # A stale bare-name registration is updated in place.
    (home / ".claude.json").write_text(json.dumps(
        {"mcpServers": {"workflow": {"command": "workflow-app",
                                     "args": ["mcp"]}}}), encoding="utf-8")
    bootstrap.register_mcp_global("claude")
    entry = json.loads((home / ".claude.json").read_text(encoding="utf-8"))[
        "mcpServers"]["workflow"]
    assert entry["command"] == app_binary_path()
    assert os.path.isabs(entry["command"])

    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(
        'model = "x"\n\n[mcp_servers.workflow]\n'
        'command = "workflow-app"\nargs = ["mcp"]\n',
        encoding="utf-8")
    bootstrap.register_mcp_global("codex")
    config = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(config)
    assert parsed["mcp_servers"]["workflow"]["command"] == app_binary_path()
    assert parsed["model"] == "x"


def test_codex_mcp_registration_escapes_windows_path(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    command = r"C:\Program Files\workflow-app\workflow-app.cmd"

    bootstrap.merge_codex_mcp(config_path, command)

    parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["workflow"] == {
        "command": command,
        "args": ["mcp"],
    }


@requires_db
def test_hook_works_without_workflow_app_on_path(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    bootstrap.install_static_resources("claude", str(project))
    if os.name == "nt":
        hook = project / ".claude" / "hooks" / "domain-guard.ps1"
        powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        assert powershell, "PowerShell is required to run the Windows hook"
        runner = [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                  "-File", str(hook)]
        no_path = os.pathsep.join([
            str(Path(sys.executable).parent),
            os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
        ])
    else:
        hook = project / ".claude" / "hooks" / "domain-guard.sh"
        runner = [str(hook)]
        no_path = "/usr/bin:/bin"
    assert app_binary_path() in hook.read_text(encoding="utf-8")
    if os.name != "nt":
        assert os.access(hook, os.X_OK)
    # PATH without the venv bin: workflow-app is not resolvable by name.
    env = dict(os.environ)
    env["PATH"] = no_path
    if os.name == "nt":
        # Python's shutil.which mirrors CreateProcess and checks the current
        # directory first on Windows; the test runs from APP_DIR, which holds
        # the source-tree workflow-app.cmd. Assert the app dir is not on PATH.
        assert all(
            Path(entry).resolve() != APP_DIR.resolve()
            for entry in env["PATH"].split(os.pathsep) if entry
        )
    else:
        assert shutil.which("workflow-app", path=env["PATH"]) is None
    payload = json.dumps({
        "tool_name": "Read",
        "tool_input": {"file_path": str(project / "notes.md")},
        "cwd": str(project),
    })
    r = subprocess.run(runner, input=payload, capture_output=True,
                       text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    payload = json.dumps({
        "tool_name": "Read",
        "tool_input": {"file_path": os.path.expanduser("~/.ssh/id_rsa")},
        "cwd": str(project),
    })
    r = subprocess.run(runner, input=payload, capture_output=True,
                       text=True, timeout=30, env=env)
    assert r.returncode == 2, r.stdout + r.stderr


# --- board helper bind/unbind ----------------------------------------------

@requires_db
def test_board_helper_bind_unbind(engine, tmp_path: Path) -> None:
    loaded = load_config()
    node_id = "test-fix-board-node"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "node_id").write_text(node_id, encoding="utf-8")
    engine.execute(
        "INSERT INTO nodes (node_id) VALUES (%s) ON CONFLICT (node_id) DO NOTHING",
        (node_id,),
    )
    cfg = Config(board_port=BOARD_PORT, db_dsn=loaded.db_dsn, run_dir=str(run_dir))
    BoardHandler.config = cfg
    server = ThreadingHTTPServer(("127.0.0.1", BOARD_PORT), BoardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    proc = _fake_agent(tmp_path)
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{BOARD_PORT}/projects?tab=helper",
                timeout=10) as resp:
            html = resp.read().decode("utf-8")
        assert "Helper binding" in html
        assert 'action="/helper/bind"' in html

        def post(path: str, fields: dict[str, str]) -> tuple[int, str]:
            data = urllib.parse.urlencode(fields).encode("utf-8")
            request = urllib.request.Request(
                f"http://127.0.0.1:{BOARD_PORT}{path}", data=data,
                method="POST")
            try:
                with urllib.request.urlopen(request, timeout=10) as resp:
                    return resp.status, resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read().decode("utf-8")

        status, body = post("/helper/bind", {
            "pid": str(proc.pid), "harness": "claude",
            "project_id": PROJECT,
        })
        assert status == 200, body
        assert resolve_role(engine, proc.pid, "claude")[0] == "helper"
        status, body = post("/helper/unbind", {
            "pid": str(proc.pid), "harness": "claude",
        })
        assert status == 200, body
        assert resolve_role(engine, proc.pid, "claude")[0] == "plane"
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        server.shutdown()
        server.server_close()
        engine.execute("DELETE FROM agents WHERE pid = %s", (proc.pid,))
        engine.execute("DELETE FROM nodes WHERE node_id = %s", (node_id,))
