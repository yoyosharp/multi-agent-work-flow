"""v7.0.6 fix4 (2026-12-31): parallel review dispatch instruction,
missing-required-artifact owner routing + stuck WAITING wake."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workflow_app.codex_wake import queue_codex_wakes
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.plane import create_task
from workflow_app.roles import declare_role
from workflow_app.wake import stuck_waiting_missing, wake_needed

PROJECT = "test-fix4-project"
NODE = "test-fix4-node"
PREFIX = "test-fix4-"
APP_DIR = Path(__file__).resolve().parent.parent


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
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'codex:9931%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    e.close()


def test_templates_parallel_dispatch_and_missing_artifact_owner():
    roles = {r["name"]: r["template"] for r in json.loads(
        (APP_DIR / "seeds" / "agent_roles.json").read_text())["agent_roles"]}
    plane, worker = roles["plane"], roles["worker"]
    # Harness-parallel dispatch, act on delivery; no override wording.
    assert "in parallel" in plane and "on delivery act at once" in plane
    assert "wait_agent" not in plane and "return immediately" not in plane
    assert "unrecorded slot wakes you" not in plane
    # Missing-artifact owner: plane routes, worker submits/surfaces.
    assert "Missing required artifact: you own routing" in plane
    assert "Both-idle" not in plane  # defect-shaped line removed (prompt-audit #16)
    assert "missing one you can produce => submit it, never idle" in worker
    assert "send_inbox naming it" in worker
    # Migration 0053 carries the same wording to live DBs.
    up = (APP_DIR / "migrations" /
          "0053_instruction_parallel_review_missing_artifact.up.sql").read_text()
    assert "on delivery act at once" in up
    assert "Missing required artifact: you own routing" in up
    assert "never idle" in up


@requires_db
def test_stuck_waiting_missing_artifact_wakes_plane_and_worker_once(engine):
    tid = PREFIX + "stuck"
    create_task(engine, "feature", "fix4 stuck", PROJECT, task_id=tid)
    declare_role(engine, "plane", pid=993101, harness="codex",
                 node_id=NODE, project_id=PROJECT, session_id="fix4-plane")
    declare_role(engine, "worker", task_id=tid, pid=993102, harness="codex",
                 node_id=NODE, project_id=PROJECT, session_id="fix4-worker")
    now = now_epoch()
    # Fresh WAITING_FOR_REVIEW at smoke-test, manual-testing.md missing:
    # not stuck yet.
    engine.execute(
        "UPDATE tasks SET phase='smoke-test',status='WAITING_FOR_REVIEW',"
        "updated_at=%s WHERE task_id=%s", (now, tid))
    assert stuck_waiting_missing(engine, task_id=tid, now=now) == []
    # Aged: stuck, missing named; both roles wake-worthy.
    engine.execute("UPDATE tasks SET updated_at=%s WHERE task_id=%s",
                   (now - 600, tid))
    stuck = stuck_waiting_missing(engine, task_id=tid, now=now)
    assert stuck and stuck[0]["missing"] == ["manual-testing.md"]
    plane_reasons = wake_needed(engine, "plane", tid)["reasons"]
    assert any("manual-testing.md" in r and "route a directive" in r
               for r in plane_reasons)
    worker_reasons = wake_needed(engine, "worker", tid)["reasons"]
    assert any("manual-testing.md" in r and "submit it" in r
               for r in worker_reasons)
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    results = queue_codex_wakes(engine, NODE, runner=runner, now=now)
    assert sorted(r["queued"] for r in results) == [True, True]
    # Idempotent: same stuck state does not re-queue.
    assert queue_codex_wakes(engine, NODE, runner=runner, now=now + 60) == []
    # Satisfied (human WAIVE closes the row): no longer stuck/wake-worthy.
    engine.execute(
        "INSERT INTO decisions (task_id,gate,verdict,decided_by,status,"
        "phase,created_at) VALUES (%s,'smoke-test-question','WAIVE',"
        "'human','RELEASED','smoke-test',%s)", (tid, now))
    assert stuck_waiting_missing(engine, task_id=tid, now=now + 120) == []
    reasons = wake_needed(engine, "plane", tid)["reasons"]
    assert not any("missing required artifact" in r for r in reasons)
