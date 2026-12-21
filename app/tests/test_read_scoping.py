"""Read-tool project scoping tests (2026-12-22).

A declared plane/worker reads its declared project only. Defaults:
A undeclared caller unscoped, B task_id IS NULL notices/inbox visible,
C workers scoped same as plane.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.health import metrics, status
from workflow_app.roles import caller_project_id, declare_role
from workflow_app.tools import get_inbox, get_notices, get_task, list_tasks

PROJ_A = "test-read-scope-a"
PROJ_B = "test-read-scope-b"
TASK_A = "test-read-scope-task-a"
TASK_B = "test-read-scope-task-b"
APP_DIR = Path(__file__).resolve().parents[1]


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
    for proj in (PROJ_A, PROJ_B):
        eng.execute(
            """INSERT INTO projects (project_id, name) VALUES (%s, %s)
               ON CONFLICT (project_id) DO NOTHING""",
            (proj, proj),
        )
    for task_id, proj in ((TASK_A, PROJ_A), (TASK_B, PROJ_B)):
        eng.execute(
            """INSERT INTO tasks (task_id, project_id, form_id, form_version,
                                  status, phase, goal, last_action_at)
               VALUES (%s, %s, 'feature', 0, 'PLANNED', 'charter', 'goal', %s)
               ON CONFLICT (task_id) DO NOTHING""",
            (task_id, proj, now_epoch()),
        )
    yield eng
    eng.close()


def _cleanup(engine, agent_ids):
    for agent_id in agent_ids:
        engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))
    for task_id in (TASK_A, TASK_B):
        engine.execute("DELETE FROM notices WHERE task_id = %s", (task_id,))
        engine.execute("DELETE FROM inbox WHERE task_id = %s", (task_id,))
    engine.execute(
        "DELETE FROM notices WHERE task_id IS NULL AND notice_type = 'read-scope-test'")
    engine.execute(
        "DELETE FROM inbox WHERE task_id IS NULL AND message_type = 'read-scope-test'")


def _notice(engine, task_id):
    row = engine.fetchone(
        """INSERT INTO notices (task_id, recipient_role, notice_type, body,
                                is_pending, created_at)
           VALUES (%s, 'plane', 'read-scope-test', '{}', true, %s)
           RETURNING notice_id""",
        (task_id, now_epoch()),
    )
    return row["notice_id"]


def _inbox(engine, task_id):
    row = engine.fetchone(
        """INSERT INTO inbox (task_id, sender, recipient_role, message_type,
                              body, status, created_at)
           VALUES (%s, 'test', 'plane', 'read-scope-test', '{}', 'HELD', %s)
           RETURNING inbox_id""",
        (task_id, now_epoch()),
    )
    return row["inbox_id"]


@requires_db
def test_declared_plane_scoped_reads(engine):
    plane = declare_role(engine, "plane", pid=99601, harness="claude",
                         project_id=PROJ_A)["agent_id"]
    worker = declare_role(engine, "worker", task_id=TASK_A, pid=99602,
                          harness="claude", project_id=PROJ_A)["agent_id"]
    try:
        assert caller_project_id(engine, plane) == PROJ_A
        assert caller_project_id(engine, None) is None
        assert caller_project_id(engine, "no-such-agent") is None

        # list_tasks: only A; explicit B refused; explicit A fine.
        ids = [r["task_id"] for r in list_tasks(engine, agent_id=plane, limit=200)]
        assert TASK_A in ids and TASK_B not in ids
        assert all(r["project_id"] == PROJ_A
                   for r in list_tasks(engine, agent_id=plane, limit=200))
        with pytest.raises(ValueError, match="cross-project read refused"):
            list_tasks(engine, project_id=PROJ_B, agent_id=plane)
        assert TASK_A in [r["task_id"] for r in
                          list_tasks(engine, project_id=PROJ_A, agent_id=plane)]
        # Worker scoped same as plane (ruling C).
        with pytest.raises(ValueError, match="cross-project"):
            list_tasks(engine, project_id=PROJ_B, agent_id=worker)

        # get_task: B refused by name, A fine, undeclared unchanged (A).
        with pytest.raises(ValueError, match="cross-project read refused"):
            get_task(engine, TASK_B, agent_id=plane)
        assert get_task(engine, TASK_A, agent_id=plane)["task"]["task_id"] == TASK_A
        assert get_task(engine, TASK_B)["task"]["task_id"] == TASK_B
        ids = [r["task_id"] for r in list_tasks(engine, limit=200)]
        assert TASK_A in ids and TASK_B in ids

        # Notices/inbox: B rows hidden, NULL rows visible (B), detail refused.
        n_a, n_b, n_null = _notice(engine, TASK_A), _notice(engine, TASK_B), _notice(engine, None)
        i_a, i_b, i_null = _inbox(engine, TASK_A), _inbox(engine, TASK_B), _inbox(engine, None)
        seen = [r["notice_id"] for r in
                get_notices(engine, recipient_role="plane", agent_id=plane, limit=200)]
        assert n_a in seen and n_null in seen and n_b not in seen
        seen = [r["inbox_id"] for r in
                get_inbox(engine, recipient_role="plane", agent_id=plane, limit=200)]
        assert i_a in seen and i_null in seen and i_b not in seen
        with pytest.raises(ValueError, match="cross-project"):
            get_notices(engine, notice_id=n_b, agent_id=plane)
        with pytest.raises(ValueError, match="cross-project"):
            get_inbox(engine, inbox_id=i_b, agent_id=plane)
        assert get_notices(engine, notice_id=n_null, agent_id=plane)
        assert get_inbox(engine, inbox_id=i_a, agent_id=plane)

        # status/metrics scoped to A; undeclared global.
        st = status(engine, agent_id=plane)
        assert st["project_id"] == PROJ_A
        a_tasks = engine.fetchone(
            "SELECT COUNT(*) AS n FROM tasks WHERE project_id = %s", (PROJ_A,))["n"]
        assert sum(st["tasks_by_status"].values()) == a_tasks
        mt = metrics(engine, agent_id=plane)
        assert mt["project_id"] == PROJ_A
        assert sum(mt["tasks_by_status"].values()) == a_tasks
        assert status(engine)["project_id"] is None
        assert sum(status(engine)["tasks_by_status"].values()) >= a_tasks + 1
    finally:
        _cleanup(engine, [plane, worker])


def test_read_scoping_in_migration_0030_and_seeds():
    up = (APP_DIR / "migrations" / "0030_read_scoping_templates.up.sql").read_text()
    down = (APP_DIR / "migrations" / "0030_read_scoping_templates.down.sql").read_text()
    assert "Read scoping: pass your agent_id" in up
    assert "Read scoping: pass your agent_id" in down
    seeds = (APP_DIR / "seeds" / "agent_roles.json").read_text()
    assert seeds.count("Read scoping: pass your agent_id") == 2
