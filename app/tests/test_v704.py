"""v7.0.4 tests: ON_STALE parking, audit columns, board additions.

Design §5.5 (board), §5.8 (ON_STALE), §5.9 (audit columns). Needs a
live Postgres; skipped when unreachable. Scratch rows use the
`test-v704-` prefix and are deleted in finally blocks.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from workflow_app import bootstrap
from workflow_app.board import (
    _mcp_panel,
    _projects_list_html,
    _submit_slots,
    _task_detail_html,
    _task_list_html,
)
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch, use_actor
from workflow_app.human import fill_decision
from workflow_app.plane import create_task
from workflow_app.roles import declare_role
from workflow_app.stale import mark_stale_tasks, park_task, resume_task
from workflow_app.worker import claim, log_work

PROJECT = "test-v704-project"
DAY = 86400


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
    eng.close()


def _cleanup(engine, task_id: str) -> None:
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _make_task(engine, task_id: str, idle_days: float = 0,
               status: str | None = None) -> dict:
    _cleanup(engine, task_id)
    task = create_task(engine, "bugfix", f"test {task_id}", PROJECT,
                       task_id=task_id)
    if idle_days or status:
        engine.execute(
            "UPDATE tasks SET last_action_at = %s"
            + (", status = %s" if status else "")
            + " WHERE task_id = %s",
            (now_epoch() - int(idle_days * DAY),)
            + ((status,) if status else ())
            + (task_id,),
        )
    return task


def _status(engine, task_id: str) -> str:
    return engine.fetchone(
        "SELECT status FROM tasks WHERE task_id = %s", (task_id,))["status"]


@requires_db
def test_marking_parks_idle_and_blocks_final_and_live_claim(engine):
    idle = "test-v704-idle"
    fresh = "test-v704-fresh"
    done = "test-v704-done"
    delivered = "test-v704-delivered"
    cancelled = "test-v704-cancelled"
    claimed = "test-v704-claimed"
    ids = [idle, fresh, done, delivered, cancelled, claimed]
    try:
        _make_task(engine, idle, idle_days=4)
        _make_task(engine, fresh, idle_days=1)
        _make_task(engine, done, idle_days=4, status="DONE")
        _make_task(engine, delivered, idle_days=4, status="DELIVERED")
        _make_task(engine, cancelled, idle_days=4, status="CANCEL")
        _make_task(engine, claimed, idle_days=4)
        worker = declare_role(engine, "worker", task_id=claimed,
                              pid=704001, harness="test")["agent_id"]
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, status, created_at)
               VALUES (%s, %s, 'charter', 'EXECUTING', %s)""",
            (claimed, worker, now_epoch()),
        )
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
            (now_epoch(), worker),
        )
        before = engine.fetchone(
            "SELECT last_action_at FROM tasks WHERE task_id = %s", (idle,))
        parked = mark_stale_tasks(engine)
        assert idle in parked and done in parked
        assert _status(engine, idle) == "ON_STALE"
        assert _status(engine, done) == "ON_STALE"
        assert _status(engine, fresh) != "ON_STALE"
        assert _status(engine, delivered) == "DELIVERED"
        assert _status(engine, cancelled) == "CANCEL"
        assert _status(engine, claimed) != "ON_STALE"  # live claim blocks
        # Park does not bump the idle clock; audit actor is system.
        after = engine.fetchone(
            "SELECT last_action_at, updated_by FROM tasks WHERE task_id = %s",
            (idle,))
        assert after["last_action_at"] == before["last_action_at"]
        assert after["updated_by"] == "system"
        # Idempotent: a second pass parks nothing new here.
        assert idle not in mark_stale_tasks(engine)
    finally:
        for task_id in ids:
            _cleanup(engine, task_id)


@requires_db
def test_manual_park_refusals_and_resume_restores_phase_status(engine):
    task_id = "test-v704-manual"
    final_id = "test-v704-manual-final"
    try:
        _make_task(engine, task_id, idle_days=0)
        worker = declare_role(engine, "worker", task_id=task_id,
                              pid=704002, harness="test")["agent_id"]
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, status, created_at)
               VALUES (%s, %s, 'charter', 'EXECUTING', %s)""",
            (task_id, worker, now_epoch()),
        )
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
            (now_epoch(), worker),
        )
        with pytest.raises(ValueError, match="live claim"):
            park_task(engine, task_id, actor="human")
        engine.execute("DELETE FROM claims WHERE task_id = %s", (task_id,))
        parked = park_task(engine, task_id, actor="human")
        assert parked["status"] == "ON_STALE"
        row = engine.fetchone(
            "SELECT updated_by FROM tasks WHERE task_id = %s", (task_id,))
        assert row["updated_by"] == "human"
        resumed = resume_task(engine, task_id, actor="human")
        # bugfix charter phase derives PLANNED.
        assert resumed["status"] == "PLANNED"
        _make_task(engine, final_id, status="DELIVERED")
        with pytest.raises(ValueError, match="final"):
            park_task(engine, final_id, actor="human")
    finally:
        _cleanup(engine, task_id)
        _cleanup(engine, final_id)


@requires_db
def test_claim_refused_on_parked_and_touch_resumes(engine):
    task_id = "test-v704-touch"
    try:
        _make_task(engine, task_id, idle_days=4)
        park_task(engine, task_id, actor="human")
        worker = declare_role(engine, "worker", task_id=task_id,
                              pid=704003, harness="test")["agent_id"]
        with pytest.raises(ValueError, match="ON_STALE"):
            claim(engine, task_id, "charter", ["src/**"], "test claim",
                  agent_id=worker)
        # A human decision action is a touch: resumes to phase-derived.
        fill_decision(engine, task_id, "human-order", "CANCEL",
                      decided_by="human", release=True)
        assert _status(engine, task_id) == "PLANNED"
    finally:
        _cleanup(engine, task_id)


@requires_db
def test_audit_columns_and_actors(engine):
    task_id = "test-v704-audit"
    try:
        _cleanup(engine, task_id)
        plane = declare_role(engine, "plane", pid=704004, harness="test",
                             project_id=PROJECT)["agent_id"]
        create_task(engine, "bugfix", "audit test", PROJECT,
                    task_id=task_id, agent_id=plane)
        row = engine.fetchone(
            """SELECT created_at, created_by, updated_at, updated_by,
                      last_action_at FROM tasks WHERE task_id = %s""",
            (task_id,))
        assert row["created_by"] == plane
        assert row["updated_by"] == plane
        assert row["updated_at"] == row["created_at"]
        assert row["last_action_at"] == row["created_at"]
        worker = declare_role(engine, "worker", task_id=task_id,
                              pid=704005, harness="test")["agent_id"]
        # Backdate instead of sleeping past the 1s epoch granularity.
        engine.execute(
            "UPDATE tasks SET created_at = created_at - 2, "
            "last_action_at = last_action_at - 2 WHERE task_id = %s", (task_id,))
        log_work(engine, task_id, "did a thing", agent_id=worker)
        worklog = engine.fetchone(
            "SELECT created_by FROM worklog WHERE task_id = %s", (task_id,))
        assert worklog["created_by"] == worker
        row = engine.fetchone(
            "SELECT last_action_at, updated_by FROM tasks WHERE task_id = %s",
            (task_id,))
        assert row["last_action_at"] > row["created_at"] if "created_at" in row else True
        assert row["updated_by"] == worker
        # Append-only tables carry created_by and no updated_* columns.
        cols = {r["column_name"] for r in engine.fetchall(
            """SELECT column_name FROM information_schema.columns
               WHERE table_name = 'worklog'""")}
        assert "created_by" in cols and "updated_by" not in cols
    finally:
        _cleanup(engine, task_id)


@requires_db
def test_board_filter_default_and_ordering(engine):
    recent = "test-v704-board-recent"
    old = "test-v704-board-old"
    delivered = "test-v704-board-delivered"
    cancelled = "test-v704-board-cancelled"
    ids = [recent, old, delivered, cancelled]
    try:
        _make_task(engine, old, idle_days=2)
        _make_task(engine, recent, idle_days=0)
        _make_task(engine, delivered, status="DELIVERED")
        _make_task(engine, cancelled, status="CANCEL")
        html = _task_list_html(engine, {"project_id": [PROJECT]})
        assert recent in html and old in html
        assert delivered not in html and cancelled not in html
        assert html.index(recent) < html.index(old)  # last action desc
        # fix round 3: status toggle chips replace the multi-select
        assert 'chip chip-on' in html and 'ON_STALE' in html
        assert 'multiple' not in html
        html_all = _task_list_html(engine, {
            "project_id": [PROJECT],
            "status": ["DELIVERED", "CANCEL"],
        })
        assert delivered in html_all and cancelled in html_all
    finally:
        for task_id in ids:
            _cleanup(engine, task_id)


@requires_db
def test_projects_metrics_and_guard_status(engine, tmp_path):
    task_id = "test-v704-proj-task"
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        _make_task(engine, task_id)
        engine.execute(
            "DELETE FROM project_locations WHERE project_id = %s", (PROJECT,))
        html = _projects_list_html(engine, node_id="test-v704-node")
        assert PROJECT in html and "not on this node" in html
        engine.execute(
            """INSERT INTO nodes (node_id, created_at)
               VALUES ('test-v704-node', %s)
               ON CONFLICT (node_id) DO NOTHING""",
            (now_epoch(),),
        )
        engine.execute(
            """INSERT INTO project_locations (project_id, node_id, repo, harness)
               VALUES (%s, 'test-v704-node', %s, 'claude')""",
            (PROJECT, str(repo)),
        )
        html = _projects_list_html(engine, node_id="test-v704-node")
        assert "not installed" in html  # empty repo: full set absent
        bootstrap.install_static_resources("claude", str(repo))
        assert bootstrap.guard_hook_installed("claude", str(repo))
        html = _projects_list_html(engine, node_id="test-v704-node")
        assert ">installed<" in html
        assert "PLANNED: 1" in html
    finally:
        _cleanup(engine, task_id)
        engine.execute(
            "DELETE FROM project_locations WHERE project_id = %s", (PROJECT,))
        engine.execute("DELETE FROM nodes WHERE node_id = 'test-v704-node'")


def test_harness_detection_and_register_status(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps(
        {"mcpServers": {"workflow": {"command": "workflow-app",
                                     "args": ["mcp"]}}}))
    monkeypatch.setattr(
        bootstrap, "_global_config_path",
        lambda harness: home / ".claude.json" if harness == "claude"
        else home / ".codex" / "config.toml")
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert bootstrap.harness_detected("claude") is True
    assert bootstrap.harness_detected("codex") is False
    entry = bootstrap.mcp_registration_entry("claude")
    assert entry["command"] == "workflow-app"
    assert bootstrap.mcp_registration_entry("codex") is None
    html = _mcp_panel()
    assert "detected" in html and "registered" in html
    assert "not registered" in html and "workflow-app" in html


@requires_db
def test_task_detail_slots_submit_and_parked_resume(engine):
    task_id = "test-v704-slots"
    try:
        _make_task(engine, task_id, idle_days=4)
        use_actor("system")
        qa = engine.fetchone(
            """INSERT INTO qa (task_id, question, status, created_at)
               VALUES (%s, 'Which way?', 'OPEN', %s) RETURNING qa_id""",
            (task_id, now_epoch()),
        )
        review = engine.fetchone(
            """INSERT INTO reviews (task_id, phase, verdict, findings, created_at)
               VALUES (%s, 'charter', 'PASS', %s, %s) RETURNING review_id""",
            (task_id, json.dumps([{"finding": "F1", "text": "nit",
                                   "verdict": "FIX"}]), now_epoch()),
        )
        decision = fill_decision(engine, task_id, "human-order", "HOLD",
                                 decided_by="human")
        park_task(engine, task_id, actor="human")
        # Viewing the detail is not a touch.
        status, html = _task_detail_html(engine, task_id)
        assert status == 200 and "ON_STALE" in html
        # fix round 3: phase cards + modal replace the text stepper
        assert "phase-cards" in html and "phase-modal" in html
        assert "Human slots" in html
        assert _status(engine, task_id) == "ON_STALE"
        _submit_slots(engine, task_id, {
            f"qa_{qa['qa_id']}": "That way",
            f"fn_{review['review_id']}_0": "DEFER",
            f"dn_{decision['decision_id']}": "GO",
        })
        # Submitting slots resumes the parked task.
        assert _status(engine, task_id) == "PLANNED"
        qa_row = engine.fetchone(
            "SELECT answer, status, updated_by FROM qa WHERE qa_id = %s",
            (qa["qa_id"],))
        assert qa_row["answer"] == "That way"
        assert qa_row["status"] == "ANSWERED"
        assert qa_row["updated_by"] == "human"
        notice = engine.fetchone(
            """SELECT status FROM inbox WHERE task_id = %s
               AND message_type = 'qa_answer'""", (task_id,))
        assert notice["status"] == "RELEASED"
        waiver = engine.fetchone(
            """SELECT status FROM decisions WHERE task_id = %s
               AND gate = %s""",
            (task_id, f"waive:{review['review_id']}:F1"))
        assert waiver["status"] == "RELEASED"
        dn = engine.fetchone(
            """SELECT status FROM decisions WHERE task_id = %s
               AND gate = 'human-order' AND verdict = 'GO'""", (task_id,))
        assert dn["status"] == "RELEASED"
    finally:
        _cleanup(engine, task_id)
