"""v7.0.6 fix10: pause/shutdown wake loop (2027-01-02 defect report).

A paused Codex plane kept being nudged: each shutdown heartbeat wrote
an agent_shutdown notice addressed to plane (wake-worthy, signature
churn) and deleted the agents row, so the next queued wake
re-registered the same agent_id with held_at NULL and the pause nudge
fired again. Combo fix: agent_shutdown notices are not wake-worthy in
either harness (still pending/readable via get_notices), and
re-registering the same agent_id on a paused node inherits held state
from its own shutdown notice belonging to the current pause. A new
successor still gets one pause wake; resume clears held as before.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from workflow_app.codex_wake import _pending, queue_codex_wakes
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.pause import set_node_paused
from workflow_app.roles import declare_role, register_agent
from workflow_app.tools import get_notices
from workflow_app.wake import wake_needed
from workflow_app.worker import heartbeat

PROJECT = "test-fix10-project"
NODE = "test-fix10-node"


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(),
                                 reason="no local Postgres")


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    eng.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s) "
        "ON CONFLICT (node_id) DO NOTHING", (NODE, now_epoch()))
    eng.execute("UPDATE nodes SET paused = false, paused_at = NULL, "
                "paused_by = NULL WHERE node_id = %s", (NODE,))
    yield eng
    eng.execute("DELETE FROM notices WHERE notice_type = 'agent_shutdown' "
                "AND body::text LIKE '%9910%'")
    eng.execute("DELETE FROM agents WHERE node_id = %s", (NODE,))
    eng.execute("UPDATE nodes SET paused = false, paused_at = NULL, "
                "paused_by = NULL WHERE node_id = %s", (NODE,))
    eng.close()


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")


def _plane(engine, pid, harness="codex", session_id="sess-fix10"):
    return declare_role(engine, "plane", pid=pid, harness=harness,
                        node_id=NODE, project_id=PROJECT,
                        session_id=session_id)


@requires_db
def test_pause_shutdown_reregister_no_second_wake(engine):
    row = _plane(engine, 991001)
    agent_id = row["agent_id"]
    runner = FakeRunner()

    # Human pause: one wind-down wake is queued.
    set_node_paused(engine, NODE, True, "human")
    assert _pending(engine, row)["needed"]
    results = queue_codex_wakes(engine, NODE, runner=runner)
    assert [r["queued"] for r in results] == [True]
    assert len(runner.calls) == 1

    # Shutdown heartbeat: notice written, registry row deleted.
    out = heartbeat(engine, agent_id, held=True, handoff="wind down",
                    successor_note="resume then decide")
    assert out["shutdown"] and out["registry_removed"]
    assert engine.fetchone(
        "SELECT agent_id FROM agents WHERE agent_id = %s",
        (agent_id,)) is None
    assert queue_codex_wakes(engine, NODE, runner=runner) == []

    # Already-queued wake delivered: same agent re-registers. Held
    # state is inherited, shutdown notice is not wake-worthy: quiet.
    row2 = register_agent(engine, agent_id=agent_id, pid=991001,
                          harness="codex", role="plane", node_id=NODE,
                          project_id=PROJECT, session_id="sess-fix10")
    assert row2["held_at"] is not None
    pending = _pending(engine, row2)
    assert pending["notices"] == 0
    assert not pending["needed"]
    assert queue_codex_wakes(engine, NODE, runner=runner) == []
    assert len(runner.calls) == 1

    # Claude parity: no pause reason, no shutdown-notice reason.
    reasons = wake_needed(engine, "plane", agent_id=agent_id)["reasons"]
    assert not any("paused" in r or "pending notice" in r for r in reasons)

    # The shutdown record stays pending/readable for the successor.
    notices = get_notices(engine, "plane", agent_id=agent_id)
    assert any(n["notice_type"] == "agent_shutdown" for n in notices)

    # Resume clears held node-wide; a later pause re-arms normally.
    set_node_paused(engine, NODE, False, "human")
    row3 = engine.fetchone(
        "SELECT * FROM agents WHERE agent_id = %s", (agent_id,))
    assert row3["held_at"] is None
    set_node_paused(engine, NODE, True, "human")
    assert _pending(engine, row3)["needed"]
    results = queue_codex_wakes(engine, NODE, runner=runner)
    assert [r["queued"] for r in results] == [True]
    assert len(runner.calls) == 2


@requires_db
def test_shutdown_notice_alone_never_wakes_new_successor_does(engine):
    # A predecessor's shutdown record alone queues nothing.
    engine.execute(
        "INSERT INTO notices (task_id, recipient_role, notice_type, "
        "body, is_pending, created_at) VALUES (NULL, 'plane', "
        "'agent_shutdown', %s, true, %s)",
        (json.dumps({"agent_id": "codex:991099", "handoff": "bye"}),
         now_epoch()))
    row = _plane(engine, 991012)
    assert row["held_at"] is None
    pending = _pending(engine, row)
    assert pending["notices"] == 0
    assert not pending["needed"]
    runner = FakeRunner()
    assert queue_codex_wakes(engine, NODE, runner=runner) == []

    # Genuinely new successor on a paused node: one pause wake.
    set_node_paused(engine, NODE, True, "human")
    assert _pending(engine, row)["needed"]
    results = queue_codex_wakes(engine, NODE, runner=runner)
    assert [r["queued"] for r in results] == [True]
    assert queue_codex_wakes(engine, NODE, runner=runner) == []
    assert len(runner.calls) == 1


@requires_db
def test_claude_shutdown_reregister_quiet(engine):
    row = _plane(engine, 991021, harness="claude", session_id=None)
    agent_id = row["agent_id"]
    set_node_paused(engine, NODE, True, "human")
    reasons = wake_needed(engine, "plane", agent_id=agent_id)["reasons"]
    assert any("paused" in r for r in reasons)

    heartbeat(engine, agent_id, held=True, handoff="wind down",
              successor_note="note")
    row2 = register_agent(engine, agent_id=agent_id, pid=991021,
                          harness="claude", role="plane", node_id=NODE,
                          project_id=PROJECT)
    assert row2["held_at"] is not None
    reasons = wake_needed(engine, "plane", agent_id=agent_id)["reasons"]
    assert not any("paused" in r or "pending notice" in r for r in reasons)
