"""Node pause tests (v7.0.5 fix, 2026-12-18): pause flag set/clear,
enforcement refusals (claim/transition/spawn), held reporting,
--wait logic, board section, /shutdown in the manifest, template
terms, wake-gate pause change.

Needs a live Postgres for DB tests; skipped when unreachable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.board import _node_pause_html
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.health import health_check
from workflow_app.pause import (
    is_node_paused,
    pause_status,
    set_node_paused,
    wait_for_held,
)
from workflow_app.plane import create_task, spawn, transition
from workflow_app.roles import declare_role
from workflow_app.static_manifest import build_shipped_manifest, load_shipped_manifest
from workflow_app.wake import wake_needed
from workflow_app.worker import claim, heartbeat, log_work

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-pause-project"
NODE = "test-pause-node"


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
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    eng.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s) "
        "ON CONFLICT (node_id) DO NOTHING", (NODE, now_epoch()))
    # A clean slate: node unpaused, no leftover test agents/tasks.
    eng.execute("UPDATE nodes SET paused = false, paused_at = NULL, "
                "paused_by = NULL WHERE node_id = %s", (NODE,))
    yield eng
    eng.execute("UPDATE nodes SET paused = false, paused_at = NULL, "
                "paused_by = NULL WHERE node_id = %s", (NODE,))
    for table in ("qa", "inbox", "notices", "worklog", "decisions",
                  "claims", "artifacts", "reviews"):
        eng.execute(f"DELETE FROM {table} WHERE task_id LIKE 'test-pause-%'")
    eng.execute("DELETE FROM agents WHERE node_id = %s", (NODE,))
    eng.execute("DELETE FROM tasks WHERE task_id LIKE 'test-pause-%'")
    eng.close()


def _plane(engine, pid: int = 880001) -> str:
    row = declare_role(engine, "plane", pid=pid, harness="claude",
                       node_id=NODE, project_id=PROJECT)
    return row["agent_id"]


def _worker(engine, task_id: str, pid: int = 880002) -> str:
    row = declare_role(engine, "worker", pid=pid, harness="claude",
                       node_id=NODE, task_id=task_id)
    return row["agent_id"]


def _task(engine, task_id: str) -> dict:
    return create_task(engine, "feature", f"test {task_id}", PROJECT,
                       task_id=task_id)


# --- flag set/clear ---------------------------------------------------------

@requires_db
def test_pause_flag_set_and_clear(engine):
    assert not is_node_paused(engine, NODE)
    status = set_node_paused(engine, NODE, True, "human")
    assert status["paused"] and status["paused_by"] == "human"
    assert status["paused_at"]
    assert is_node_paused(engine, NODE)
    assert NODE in health_check(engine)["paused_nodes"]
    status = set_node_paused(engine, NODE, False, "human")
    assert not status["paused"] and status["paused_at"] is None
    assert not is_node_paused(engine, NODE)


@requires_db
def test_pause_status_states_and_clean(engine):
    task = _task(engine, "test-pause-states")
    plane_id = _plane(engine)
    worker_id = _worker(engine, task["task_id"])
    set_node_paused(engine, NODE, True, "human")
    status = pause_status(engine, NODE)
    states = {a["agent_id"]: a["state"] for a in status["agents"]}
    assert states[plane_id] == "working"
    assert states[worker_id] == "working"
    assert not status["clean"]
    heartbeat(engine, plane_id, held=True)
    heartbeat(engine, worker_id, held=True)
    status = pause_status(engine, NODE)
    assert status["counts"] == {"working": 0, "held": 2, "stale": 0}
    assert status["clean"]
    # Resume clears held reports node-wide.
    set_node_paused(engine, NODE, False, "human")
    status = pause_status(engine, NODE)
    assert all(a["held_at"] is None for a in status["agents"])


@requires_db
def test_stale_agent_does_not_block_clean(engine):
    task = _task(engine, "test-pause-stale")
    worker_id = _worker(engine, task["task_id"])
    engine.execute(
        "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
        (now_epoch() - 31 * 60, worker_id))
    set_node_paused(engine, NODE, True, "human")
    status = pause_status(engine, NODE)
    assert status["counts"]["stale"] == 1
    assert status["clean"]


# --- enforcement ------------------------------------------------------------

@requires_db
def test_enforcement_refuses_claim_transition_spawn(engine):
    task = _task(engine, "test-pause-enforce")
    engine.execute(
        "UPDATE tasks SET phase = 'plan', status = 'IN_PROGRESS' "
        "WHERE task_id = %s", (task["task_id"],))
    task["phase"] = "plan"
    plane_id = _plane(engine)
    worker_id = _worker(engine, task["task_id"])
    set_node_paused(engine, NODE, True, "human")
    with pytest.raises(ValueError, match="paused"):
        claim(engine, task["task_id"], task["phase"],
              reason="start work", agent_id=worker_id)
    with pytest.raises(ValueError, match="paused"):
        transition(engine, task["task_id"], phase="plan",
                   agent_id=plane_id)
    with pytest.raises(ValueError, match="paused"):
        spawn(engine, "worker", task["task_id"], task["phase"],
              agent_id=plane_id)
    # Board/CLI spawn path: no agent row, explicit node.
    with pytest.raises(ValueError, match="paused"):
        spawn(engine, "worker", task["task_id"], task["phase"],
              node_id=NODE)
    # Finishing-step writes stay open for the wind-down.
    entry = log_work(engine, task["task_id"], "winding down",
                     agent_id=worker_id)
    assert entry
    # Resume re-opens the tools.
    set_node_paused(engine, NODE, False, "human")
    result = claim(engine, task["task_id"], task["phase"],
                   reason="start work", agent_id=worker_id)
    assert result["status"] in ("DECLARED", "EXECUTING")


@requires_db
def test_heartbeat_carries_node_paused_and_held(engine):
    task = _task(engine, "test-pause-heartbeat")
    worker_id = _worker(engine, task["task_id"])
    row = heartbeat(engine, worker_id)
    assert row["node_paused"] is False and row["held_at"] is None
    set_node_paused(engine, NODE, True, "human")
    row = heartbeat(engine, worker_id)
    assert row["node_paused"] is True and row["paused_by"] == "human"
    row = heartbeat(engine, worker_id, held=True)
    assert row["held_at"] is not None
    row = heartbeat(engine, worker_id, held=False)
    assert row["held_at"] is None


# --- --wait logic -----------------------------------------------------------

@requires_db
def test_wait_for_held_until_clean(engine):
    task = _task(engine, "test-pause-wait")
    worker_id = _worker(engine, task["task_id"])
    set_node_paused(engine, NODE, True, "human")
    sleeps = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        heartbeat(engine, worker_id, held=True)

    result = wait_for_held(engine, NODE, timeout_seconds=60,
                           poll_interval_seconds=5, sleep=fake_sleep)
    assert result["clean"] and not result["timed_out"]
    assert sleeps == [5]


@requires_db
def test_wait_for_held_timeout(engine):
    task = _task(engine, "test-pause-wait-timeout")
    _worker(engine, task["task_id"])
    set_node_paused(engine, NODE, True, "human")
    clock = {"t": 0.0}

    def fake_sleep(seconds: float) -> None:
        clock["t"] += seconds

    result = wait_for_held(engine, NODE, timeout_seconds=12,
                           poll_interval_seconds=5, sleep=fake_sleep,
                           clock=lambda: clock["t"])
    assert result["timed_out"] and not result["clean"]
    assert result["counts"]["working"] == 1


# --- wake-gate --------------------------------------------------------------

@requires_db
def test_wake_needed_on_pause_and_resume(engine):
    task = _task(engine, "test-pause-wake")
    worker_id = _worker(engine, task["task_id"])
    verdict = wake_needed(engine, "worker", task["task_id"],
                          agent_id=worker_id)
    assert not any("paused" in r for r in verdict["reasons"])
    set_node_paused(engine, NODE, True, "human")
    verdict = wake_needed(engine, "worker", task["task_id"],
                          agent_id=worker_id)
    assert verdict["needed"]
    assert any("paused" in r for r in verdict["reasons"])
    heartbeat(engine, worker_id, held=True)
    verdict = wake_needed(engine, "worker", task["task_id"],
                          agent_id=worker_id)
    assert not any("paused" in r for r in verdict["reasons"])
    # Resume with the held report still standing wakes the agent;
    # set_node_paused clears held, so re-stamp to model an agent that
    # reported held after the resume landed.
    set_node_paused(engine, NODE, False, "human")
    heartbeat(engine, worker_id, held=True)
    verdict = wake_needed(engine, "worker", task["task_id"],
                          agent_id=worker_id)
    assert any("resumed" in r for r in verdict["reasons"])


# --- board + manifest + templates -------------------------------------------

@requires_db
def test_board_pause_section(engine):
    task = _task(engine, "test-pause-board")
    _worker(engine, task["task_id"])
    html = _node_pause_html(engine, NODE)
    assert "Pause node" in html and 'action="/node/pause"' in html
    set_node_paused(engine, NODE, True, "human")
    html = _node_pause_html(engine, NODE)
    assert "Node paused" in html and 'action="/node/resume"' in html
    assert "working" in html


def test_shutdown_command_in_manifest():
    shipped = load_shipped_manifest()
    assert shipped == build_shipped_manifest()
    dests = {f["dest"] for f in shipped["files"]}
    assert ".claude/commands/shutdown.md" in dests
    assert ".agents/skills/shutdown/SKILL.md" in dests
    text = (APP_DIR / "bootstrap" / "commands" / "shutdown.md").read_text(
        encoding="utf-8")
    assert "node_pause" in text and "held" in text
    assert "Do NOT stop the daemon" in text
    codex_text = (APP_DIR / "bootstrap" / "codex" / "skills" / "shutdown" / "SKILL.md").read_text(
        encoding="utf-8")
    assert "node_pause" in codex_text and "held" in codex_text
    assert "Do NOT stop the daemon" in codex_text


def test_templates_carry_pause_discipline():
    seeds = json.loads(
        (APP_DIR / "seeds" / "agent_roles.json").read_text(encoding="utf-8"))
    templates = {row["name"]: row["template"]
                 for row in seeds["agent_roles"]}
    for role in ("plane", "worker"):
        assert "Node pause" in templates[role]
        assert "heartbeat(held=true)" in templates[role]
    for command in ("control-plane.md", "worker.md"):
        text = (APP_DIR / "bootstrap" / "commands" / command).read_text(
            encoding="utf-8")
        assert "node_paused" in text, command
    migration = (APP_DIR / "migrations" / "0024_node_pause.up.sql").read_text(
        encoding="utf-8")
    assert "Node pause" in migration and "held_at" in migration
