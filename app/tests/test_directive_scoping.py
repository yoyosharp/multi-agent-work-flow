"""2026-12-24 decision-208 fixes: directive scoping on fill_decision
(named executor, worker-claimable phase anchor, stale artifact state,
executor-scoped inbox) + blocked-surface template rule, migration 0038.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.human import fill_decision
from workflow_app.plane import create_task
from workflow_app.roles import declare_role

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-directive-project"
PREFIX = "test-directive-"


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
    yield eng
    for table in ("inbox", "notices", "worklog", "decisions", "claims",
                  "artifacts", "reviews"):
        eng.execute(f"DELETE FROM {table} WHERE task_id LIKE '{PREFIX}%'")
    eng.execute(f"DELETE FROM agents WHERE task_id LIKE '{PREFIX}%'")
    eng.execute("DELETE FROM agents WHERE agent_id LIKE 'claude:998%'")
    eng.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    eng.close()


def _task(engine, suffix, phase="plan-review"):
    task_id = PREFIX + suffix
    create_task(engine, "feature", f"test {task_id}", PROJECT,
                task_id=task_id)
    engine.execute(
        "UPDATE tasks SET phase = %s, status = 'IN_PROGRESS' "
        "WHERE task_id = %s", (phase, task_id))
    return task_id


def _artifact(engine, task_id, name, content_ref, phase="plan"):
    engine.execute(
        """INSERT INTO artifacts (task_id, name, phase, kind, required,
                                  content_ref, created_at)
           VALUES (%s, %s, %s, 'document', FALSE, %s, %s)""",
        (task_id, name, phase, content_ref, now_epoch()))


def _inbox(engine, task_id):
    rows = engine.fetchall(
        """SELECT recipient_role, body FROM inbox WHERE task_id = %s
           AND message_type = 'gate_decision' ORDER BY inbox_id""",
        (task_id,))
    return [(r["recipient_role"], json.loads(r["body"])) for r in rows]


@requires_db
def test_unnamed_executor_refused(engine):
    task_id = _task(engine, "unnamed")
    with pytest.raises(ValueError, match="executor is unnamed"):
        fill_decision(engine, task_id, "plan-approval", "APPROVE",
                      directive="re-submit INLINE", release=True)
    with pytest.raises(ValueError, match="not a role"):
        fill_decision(engine, task_id, "plan-approval", "APPROVE",
                      directive="do it", executor="claude:998999",
                      release=True)
    assert _inbox(engine, task_id) == []


@requires_db
def test_worker_duty_anchored_plan_review_refused(engine):
    # Decision 208 shape: worker duty anchored at plan-review close.
    task_id = _task(engine, "anchor")
    with pytest.raises(ValueError, match="cannot claim.*plane-side"):
        fill_decision(
            engine, task_id, "plan-approval", "APPROVE",
            directive="worker: re-submit INLINE at plan-review close",
            executor="worker", release=True)
    with pytest.raises(ValueError, match="cannot claim"):
        fill_decision(
            engine, task_id, "plan-approval", "APPROVE",
            directive="worker: submit the plan text",
            executor="worker", directive_phase="plan-review",
            release=True)
    assert _inbox(engine, task_id) == []


@requires_db
def test_stale_inline_directive_refused_partial_warns(engine):
    task_id = _task(engine, "stale")
    _artifact(engine, task_id, "plan.md", "# Plan\ninline body")
    with pytest.raises(ValueError, match="already inline"):
        fill_decision(engine, task_id, "plan-approval", "APPROVE",
                      directive="worker: re-submit plan.md INLINE",
                      executor="worker", release=True)
    # Partial staleness: one inline, one still path-ref -> warn, record.
    _artifact(engine, task_id, "brief-impl.md",
              ".worktree/x/brief-impl.md", phase="charter")
    ok = fill_decision(
        engine, task_id, "plan-approval", "APPROVE",
        directive="worker: re-submit plan.md and brief-impl.md INLINE",
        executor="worker", release=True)
    assert ok["status"] == "RELEASED"
    assert any("partly stale" in w for w in ok["warnings"])


@requires_db
def test_worker_directive_scoped_to_worker_inbox(engine):
    task_id = _task(engine, "worker")
    ok = fill_decision(
        engine, task_id, "plan-approval", "APPROVE",
        directive="worker: claim impl and submit impl-commits",
        executor="worker", release=True)
    assert ok["recipient_role"] == "worker"
    assert any("not the task's current pointer" in w
               for w in ok["warnings"])
    inbox = _inbox(engine, task_id)
    assert len(inbox) == 1 and inbox[0][0] == "worker"
    body = inbox[0][1]
    assert body["executor_role"] == "worker"
    assert "plan-review" not in json.dumps(body)


@requires_db
def test_plane_pointer_directive_stays_plane_side(engine):
    task_id = _task(engine, "plane")
    ok = fill_decision(
        engine, task_id, "plan-approval", "APPROVE",
        directive="plane: transition plan-review -> impl after approval",
        executor="plane", release=True)
    assert ok["recipient_role"] == "plane"
    inbox = _inbox(engine, task_id)
    assert len(inbox) == 1 and inbox[0][0] == "plane"


@requires_db
def test_review_subagent_directive_seat_scoped(engine):
    # No reviewer role: executor='reviewer' is refused by name, and a
    # review-subagent duty must stay inside the review seat (it resolves
    # to the plane, which dispatches it and calls record_review).
    task_id = _task(engine, "reviewer", phase="final-review")
    with pytest.raises(ValueError, match="reviewer.*refused"):
        fill_decision(engine, task_id, "human-review", "PASS",
                      directive="reviewer: record the final-review verdict",
                      executor="reviewer", release=True)
    with pytest.raises(ValueError, match="outside the review seat"):
        fill_decision(engine, task_id, "human-review", "PASS",
                      directive="review-subagent: fix the impl code",
                      executor="review-subagent", directive_phase="impl",
                      release=True)
    ok = fill_decision(
        engine, task_id, "human-review", "PASS",
        directive="review-subagent: record the final-review verdict",
        executor="review-subagent", release=True)
    assert ok["recipient_role"] == "plane"
    assert ok["executor"] == "review-subagent"
    assert ok["executor_role"] == "plane"


@requires_db
def test_executor_agent_id_and_routed_to(engine):
    task_id = _task(engine, "agentid", phase="fix")
    worker = declare_role(engine, "worker", pid=998001, harness="claude",
                          task_id=task_id)["agent_id"]
    ok = fill_decision(engine, task_id, "fix-routing", "routed",
                       directive="apply the adjudicated fix",
                       routed_to=worker, release=True)
    assert ok["executor_role"] == "worker" and ok["executor"] == worker


def test_templates_directive_and_blocked_surface():
    seeds = json.loads((APP_DIR / "seeds/agent_roles.json").read_text())
    by_name = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    for name, template in by_name.items():
        assert "Blocked surface (no workaround)" in template, name
        assert "surface the exact refusal" in template, name
        assert "never improvise a spawn, route, claim, or artifact" \
            in template, name
    assert "Directive scoping" in by_name["plane"]
    assert "phase pointer is plane-side" in by_name["plane"]
    assert "Gate directive" in by_name["worker"]
    assert "do not claim that phase" in by_name["worker"]
    up = (APP_DIR / "migrations"
          / "0038_directive_scoping_blocked_surface_templates.up.sql"
          ).read_text()
    down = (APP_DIR / "migrations"
            / "0038_directive_scoping_blocked_surface_templates.down.sql"
            ).read_text()
    assert up.count("Blocked surface (no workaround)") == 10  # body + guard, x5 roles
    assert "Directive scoping" in up and "Gate directive" in up
    assert down.count("Blocked surface") == 5


@requires_db
def test_migration_0038_idempotent(engine):
    up = (APP_DIR / "migrations"
          / "0038_directive_scoping_blocked_surface_templates.up.sql"
          ).read_text()
    down = (APP_DIR / "migrations"
            / "0038_directive_scoping_blocked_surface_templates.down.sql"
            ).read_text()
    original = {r["name"]: r["template"] for r in engine.fetchall(
        "SELECT name, template FROM agent_roles")}
    try:
        engine.execute(down)
        engine.execute(up)
        after = {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")}
        engine.execute(up)
        assert {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")} == after
        assert all("Blocked surface" in t for t in after.values())
        assert "Directive scoping" in after["plane"]
        engine.execute(down)
        assert all("Blocked surface" not in r["template"]
                   for r in engine.fetchall(
                       "SELECT template FROM agent_roles"))
    finally:
        for name, template in original.items():
            engine.execute(
                "UPDATE agent_roles SET template = %s WHERE name = %s",
                (template, name))
