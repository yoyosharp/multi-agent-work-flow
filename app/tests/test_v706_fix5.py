"""v7.0.6 fix5 (2026-12-31 queue): actor handoff no-skip, ETA wake
registration grace/backoff, selftest env isolation + full failures,
resume timestamp, token cost-weighted/classifier category, and
D1/D4/force-deregister code checks."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.selftest import _parse_pytest_tail, _selftest_env
from workflow_app.tokens import (categorize, cost_weighted,
                                 parse_claude_transcript,
                                 summarize_categories)
from workflow_app.wake import eta_bucket, wake_needed

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT = "test-fix5-project"
NODE = "test-fix5-node"
PREFIX = "test-fix5-"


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
    e.execute("INSERT INTO projects (project_id,name) VALUES (%s,%s) "
              "ON CONFLICT DO NOTHING", (PROJECT, PROJECT))
    e.execute("INSERT INTO nodes (node_id,created_at) VALUES (%s,%s) "
              "ON CONFLICT DO NOTHING", (NODE, now_epoch()))
    e.execute("UPDATE nodes SET paused=false WHERE node_id=%s", (NODE,))
    yield e
    for t in ("notices", "inbox", "worklog", "claims", "artifacts",
              "reviews", "decisions", "qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'test-fix5%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    e.close()


def test_actor_handoff_and_eta_templates_and_migration():
    roles = {r["name"]: r["template"] for r in json.loads(
        (APP_DIR / "seeds" / "agent_roles.json").read_text())["agent_roles"]}
    assert "Actor handoff: finish only your phase" in roles["plane"]
    assert "never skip or do the next phase" in roles["plane"]
    assert "wait for their claim/action" in roles["plane"]
    assert "never skip/do the next actor's phase" in roles["worker"]
    assert "eta_seconds" in roles["plane"] and "eta_seconds" in roles["worker"]
    up = (APP_DIR / "migrations" /
          "0054_eta_wake_actor_handoff_token_category.up.sql").read_text()
    assert "Actor handoff" in up and "wake_eta_at" in up
    assert "category" in up and "cold_miss_calls" in up


def test_selftest_env_isolation_and_full_failures(monkeypatch):
    monkeypatch.setenv("WORKFLOW_HARNESS", "claude")
    monkeypatch.setenv("WORKFLOW_BOARD_PORT", "9999")
    monkeypatch.setenv("db_url", "real:5432/real")
    env = _selftest_env("postgresql://x/workflow_selftest")
    assert "WORKFLOW_HARNESS" not in env
    assert "WORKFLOW_BOARD_PORT" not in env and "db_url" not in env
    assert env["WORKFLOW_DB_DSN"].endswith("workflow_selftest")
    out = "\n".join([f"FAILED tests/test_{i}.py::test_x" for i in range(7)]
                    + ["ERROR tests/test_y.py::test_z",
                       "5 failed, 10 passed, 1 skipped in 1s"])
    parsed = _parse_pytest_tail(out)
    assert len(parsed["failures"]) == 7 and len(parsed["errors"]) == 1
    assert parsed["failed"] == 5 and parsed["passed"] == 10


def test_eta_bucket_grace_and_backoff():
    eta = 1_000_000
    assert eta_bucket(eta, eta + 30) == 0          # grace
    assert eta_bucket(eta, eta + 61) == 1          # first nudge
    assert eta_bucket(eta, eta + 300) > 1          # backoff re-arm
    assert eta_bucket(eta, eta + 5000) > eta_bucket(eta, eta + 300)
    assert eta_bucket(None, eta + 9999) == 0


def test_token_cost_weighted_classifier_category(tmp_path):
    assert categorize("deepseek/deepseek-v4-flash") == "classifier"
    assert categorize("glm-5.3") == "workflow"
    # cache-read at 2% of input: 100k cached ~= 2k uncached
    assert cost_weighted({"fresh": 0, "cache_read": 100_000}) == 2000
    assert cost_weighted({"fresh": 1000}, peak=True) == 2000
    rows = [
        {"category": "workflow", "calls": 2, "fresh": 1000,
         "cache_read": 99000, "cache_creation": 0, "output_tokens": 100,
         "cold_miss_calls": 1},
        {"category": "classifier", "calls": 10, "fresh": 5000,
         "cache_read": 95000, "cache_creation": 0, "output_tokens": 50,
         "cold_miss_calls": 0},
    ]
    summary = summarize_categories(rows)
    assert summary["classifier"]["input_all"] == 100_000
    assert summary["classifier"]["cost_share"] > 0
    assert summary["workflow"]["cold_miss_calls"] == 1
    # Transcript parse splits category + counts cold misses.
    path = tmp_path / "s.jsonl"
    lines = []
    for i, model in enumerate(("glm-5.3", "deepseek-v4-flash")):
        lines.append(json.dumps({
            "sessionId": "s1", "timestamp": "2026-12-31T00:00:00Z",
            "message": {"id": f"m{i}", "model": model, "usage": {
                "input_tokens": 100, "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0, "output_tokens": 5}}}))
    path.write_text("\n".join(lines))
    agg = parse_claude_transcript(path)
    cats = {k[2] for k in agg}
    assert cats == {"workflow", "classifier"}
    assert all(b["cold_miss_calls"] == 1 for b in agg.values())


def test_d1_d4_spawn_consumed_only_when_child_alive():
    src = (APP_DIR / "src/workflow_app/adapters.py").read_text()
    assert "not alive; spawn not consumed" in src
    daemon = (APP_DIR / "src/workflow_app/daemon.py").read_text()
    # 'consumed' log line only on spawned result, failures log failed.
    assert 'result.get("spawned")' in daemon
    assert "spawn notice %s consumed" in daemon
    assert "spawn notice %s failed" in daemon


@requires_db
def test_eta_registration_wake_and_clear_on_artifact(engine):
    from workflow_app.plane import create_task
    from workflow_app.roles import declare_role
    from workflow_app.worker import heartbeat
    tid = PREFIX + "eta"
    create_task(engine, "feature", "fix5 eta", PROJECT, task_id=tid)
    worker = declare_role(engine, "worker", task_id=tid, pid=993501,
                          harness="codex", project_id=PROJECT,
                          node_id=NODE)["agent_id"]
    engine.execute("UPDATE agents SET agent_id=%s WHERE agent_id=%s",
                   ("test-fix5-worker", worker))
    worker = "test-fix5-worker"
    row = heartbeat(engine, worker, eta_seconds=60, awaiting="plan.md")
    assert row["wake_eta_at"] >= now_epoch() + 50
    # Not due yet.
    assert not wake_needed(engine, "worker", tid, worker)["needed"] or \
        "ETA" not in " ".join(
            wake_needed(engine, "worker", tid, worker)["reasons"])
    # Age past ETA+grace: due.
    engine.execute("UPDATE agents SET wake_eta_at=%s WHERE agent_id=%s",
                   (now_epoch() - 120, worker))
    reasons = wake_needed(engine, "worker", tid, worker)["reasons"]
    assert any("ETA wake point passed" in r for r in reasons)
    # Awaited artifact arrives: no ETA nudge.
    engine.execute(
        "INSERT INTO artifacts (task_id,name,phase,created_at) "
        "VALUES (%s,'plan.md','plan',%s)", (tid, now_epoch()))
    reasons = wake_needed(engine, "worker", tid, worker)["reasons"]
    assert not any("ETA wake point" in r for r in reasons)
    # Clear + validation.
    heartbeat(engine, worker, eta_seconds=0)
    row = engine.fetchone(
        "SELECT wake_eta_at FROM agents WHERE agent_id=%s", (worker,))
    assert row["wake_eta_at"] is None
    with pytest.raises(ValueError):
        heartbeat(engine, worker, eta_seconds=999999)


@requires_db
def test_resume_does_not_stamp_last_action_and_force_deregister(engine):
    from workflow_app.plane import create_task
    from workflow_app.roles import declare_role, force_deregister
    from workflow_app.stale import mark_stale_tasks, park_task, resume_task
    tid = PREFIX + "resume"
    create_task(engine, "bugfix", "fix5 resume", PROJECT, task_id=tid)
    old = now_epoch() - 4 * 86400
    engine.execute("UPDATE tasks SET last_action_at=%s WHERE task_id=%s",
                   (old, tid))
    park_task(engine, tid, actor="human")
    resumed = resume_task(engine, tid, actor="human")
    assert resumed["status"] != "ON_STALE"
    row = engine.fetchone(
        "SELECT last_action_at FROM tasks WHERE task_id=%s", (tid,))
    assert row["last_action_at"] == old  # resume does not stamp
    # Grace via updated_at: not instantly re-parked.
    assert tid not in mark_stale_tasks(engine)
    # Force deregister: human-only, audited, claims released.
    worker = declare_role(engine, "worker", task_id=tid, pid=993502,
                          harness="codex", project_id=PROJECT,
                          node_id=NODE)["agent_id"]
    with pytest.raises(Exception):
        force_deregister(engine, worker, actor="plane")
    out = force_deregister(engine, worker, actor="human")
    assert out["deregistered"] is True
    assert engine.fetchone(
        "SELECT agent_id FROM agents WHERE agent_id=%s", (worker,)) is None
