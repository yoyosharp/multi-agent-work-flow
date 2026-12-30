"""v7.0.6 fix3 (2026-12-30): guard $null, review wake, impl FAIL route,
spawn phase boundary, Windows .cmd prompt, role-filter activation."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

import workflow_app.adapters as adapters
from workflow_app.adapters import _prepare_launch
from workflow_app.codex_wake import queue_codex_wakes
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.guard import _bash_write_targets
from workflow_app.plane import create_task, spawn, transition
from workflow_app.roles import RoleError, declare_role
from workflow_app.wake import wake_needed

PROJECT = "test-fix3-project"
NODE = "test-fix3-node"
PREFIX = "test-fix3-"


def _db() -> bool:
    try:
        e = connect(load_config().db_dsn)
        ok = e.health().get("ok")
        e.close()
        return bool(ok)
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db(), reason="no local Postgres")


@pytest.fixture()
def engine():
    e = connect(load_config().db_dsn)
    e.execute(
        "INSERT INTO projects (project_id,name) VALUES (%s,%s) "
        "ON CONFLICT DO NOTHING", (PROJECT, PROJECT))
    e.execute(
        "INSERT INTO nodes (node_id,created_at) VALUES (%s,%s) "
        "ON CONFLICT DO NOTHING", (NODE, now_epoch()))
    e.execute("UPDATE nodes SET paused=false WHERE node_id=%s", (NODE,))
    yield e
    for t in ("notices", "inbox", "worklog", "claims", "artifacts",
              "reviews", "decisions", "qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'codex:9930%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    e.close()


# --- guard $null / quoted > / here-string ---------------------------------

@pytest.mark.parametrize("command,expected", [
    ("Get-ChildItem 2>$null", []),
    ("foo > $null", []),
    ("foo 2> $null; echo hi", []),
    ("foo > NUL", []),
    ("foo 2>nul", []),
    ("cmd 2>&1", []),
    ("echo x > out.txt", ["out.txt"]),
    ("echo x 2> log.txt", ["log.txt"]),
    ("Select-String -Pattern '>' foo", []),
    ("rg -n 'a>b' . 2>$null | Select-Object -First 5", []),
    ("echo 'x > y' > out.txt", ["out.txt"]),
    ("tee file.txt", ["file.txt"]),
])
def test_guard_write_targets_powershell(command, expected):
    assert _bash_write_targets(command) == expected


def test_guard_here_string_body_is_data():
    command = ("Add-Type -TypeDefinition @'\n"
               "class X { string s = '<exited>'; }\n'@")
    assert _bash_write_targets(command) == []


# --- Windows .cmd prompt + role env ----------------------------------------

def test_prepare_launch_cmd_prompt_to_stdin():
    with patch.object(adapters.shutil, "which",
                      lambda x: r"C:\npm\codex.cmd"):
        launch, stdin = _prepare_launch(
            ["codex", "exec", "--json", "boot\n\nYour assignment: worker"],
            windows=True)
    assert launch[-1] == "-" and "Your assignment" in stdin
    assert all("\n" not in a for a in launch)
    with patch.object(adapters.shutil, "which",
                      lambda x: r"C:\npm\claude.cmd"):
        launch, stdin = _prepare_launch(
            ["claude", "--print", "--", "boot\n\nassign"], windows=True)
    assert "--" not in launch and "assign" in stdin
    launch, stdin = _prepare_launch(["codex", "exec", "a\nb"], windows=False)
    assert stdin is None and launch[-1] == "a\nb"


def test_launch_sets_role_env(tmp_path):
    seen = {}

    class FakeProc:
        pid = 4242
        stdin = None

    def fake_popen(command, **options):
        seen.update(options)
        return FakeProc()

    with patch.object(adapters.subprocess, "Popen", fake_popen):
        adapters._launch(["codex", "exec", "hi"], str(tmp_path),
                         tmp_path / "x.log", role="worker")
    assert seen["env"]["WORKFLOW_MCP_ROLE"] == "worker"


# --- DB-backed: transition / spawn / wake ----------------------------------

@requires_db
def test_impl_fail_route_and_spawn_boundary(engine):
    tid = PREFIX + "implfail"
    create_task(engine, "feature", "fix3", PROJECT, task_id=tid)
    plane = declare_role(engine, "plane", pid=993001, harness="codex",
                         node_id=NODE, project_id=PROJECT,
                         session_id="fix3-plane")["agent_id"]
    engine.execute(
        "UPDATE tasks SET phase='impl',status='IN_PROGRESS' WHERE task_id=%s",
        (tid,))
    # No recorded FAIL: impl -> fix refused (not a gate skip).
    with pytest.raises(ValueError, match="no recorded FAIL"):
        transition(engine, tid, phase="fix", evidence="FAIL", agent_id=plane)
    # Spawn ahead of pointer refused.
    with pytest.raises(RoleError, match="not the task's current phase"):
        spawn(engine, "worker", tid, "fix", agent_id=plane)
    engine.execute(
        "INSERT INTO reviews (task_id,phase,reviewer,verdict,findings,"
        "created_at) VALUES (%s,'code-review','eval','FAIL','[]',%s)",
        (tid, now_epoch()))
    with pytest.raises(ValueError, match="needs evidence"):
        transition(engine, tid, phase="fix", agent_id=plane)
    moved = transition(engine, tid, phase="fix", evidence="review FAIL F1",
                       agent_id=plane)
    assert moved["phase"] == "fix"
    # Spawn at current phase works.
    assert spawn(engine, "worker", tid, "fix", agent_id=plane)["spawned"]


@requires_db
def test_review_reminder_wakes_plane_once(engine):
    tid = PREFIX + "wake"
    create_task(engine, "feature", "fix3 wake", PROJECT, task_id=tid)
    declare_role(engine, "plane", pid=993002, harness="codex",
                 node_id=NODE, project_id=PROJECT, session_id="fix3-sess")
    engine.execute(
        "UPDATE tasks SET phase='code-review',status='WAITING_FOR_REVIEW' "
        "WHERE task_id=%s", (tid,))
    now = now_epoch()
    # Fresh slot: no reminder yet.
    engine.execute(
        "INSERT INTO reviews (task_id,phase,verdict,findings,created_at) "
        "VALUES (%s,'code-review',NULL,'[]',%s)", (tid, now))
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    assert queue_codex_wakes(engine, NODE, runner=runner, now=now) == []
    # Aged slot: one wake, idempotent on repeat, clears on record.
    engine.execute(
        "UPDATE reviews SET created_at=%s WHERE task_id=%s",
        (now - 600, tid))
    results = queue_codex_wakes(engine, NODE, runner=runner, now=now)
    assert [r["queued"] for r in results] == [True]
    assert queue_codex_wakes(engine, NODE, runner=runner, now=now + 60) == []
    assert wake_needed(engine, "plane")["needed"] is True
    engine.execute(
        "UPDATE reviews SET verdict='FAIL' WHERE task_id=%s", (tid,))
    assert queue_codex_wakes(engine, NODE, runner=runner, now=now + 120) == []
    # wake_needed may still see other pending rows; review reason is gone.
    reasons = wake_needed(engine, "plane")["reasons"]
    assert not any("unrecorded review" in r for r in reasons)
