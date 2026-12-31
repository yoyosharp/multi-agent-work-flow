"""Regression: a waiting plane is not dead after a long task execution.

The plane's Codex session waits while a worker runs a long task and
does not call MCP tools, so its heartbeat ages past stale_after. The
reaper must not delete that live row, and Codex wake must still queue
pending work to it.
"""

from __future__ import annotations

import subprocess

import pytest

from workflow_app import board, roles, worker
from workflow_app.codex_wake import queue_codex_wakes
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.guard import resolve_role
from workflow_app.human import fill_decision
from workflow_app.pause import pause_status, set_node_paused
from workflow_app.plane import create_task
from workflow_app import plane
from workflow_app.stale import clear_dead_agents, live_claim

PROJECT = "test-fix2-project"
NODE = "test-fix2-node"
PREFIX = "v706fix2-"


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
    yield eng
    for table in ("qa", "inbox", "notices", "worklog", "decisions",
                  "claims", "artifacts", "reviews"):
        eng.execute(f"DELETE FROM {table} WHERE task_id LIKE %s",
                    (f"{PREFIX}%",))
    eng.execute("DELETE FROM notices WHERE body::text LIKE %s", (f"%{PREFIX}%",))
    eng.execute("DELETE FROM worklog WHERE agent_id LIKE %s", (f"{PREFIX}%",))
    eng.execute("DELETE FROM claims WHERE worker_id LIKE %s", (f"{PREFIX}%",))
    eng.execute("DELETE FROM agents WHERE agent_id LIKE %s", (f"{PREFIX}%",))
    eng.execute("DELETE FROM tasks WHERE task_id LIKE %s", (f"{PREFIX}%",))
    eng.execute(
        "UPDATE nodes SET paused = false, paused_at = NULL, paused_by = NULL "
        "WHERE node_id = %s", (NODE,))
    eng.close()


def _insert_agent(engine, suffix, role, *, pid, last_heartbeat,
                  harness="codex", session_id="sess-fix2"):
    agent_id = f"{PREFIX}{suffix}"
    engine.execute(
        """INSERT INTO agents
           (agent_id, pid, harness, role, task_id, node_id, project_id,
            last_heartbeat, registered_at, session_id)
           VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s, %s)
           ON CONFLICT (agent_id) DO UPDATE
           SET pid = EXCLUDED.pid, harness = EXCLUDED.harness,
               role = EXCLUDED.role, node_id = EXCLUDED.node_id,
               project_id = EXCLUDED.project_id,
               last_heartbeat = EXCLUDED.last_heartbeat,
               session_id = EXCLUDED.session_id""",
        (agent_id, pid, harness, role, NODE, PROJECT,
         last_heartbeat, last_heartbeat, session_id),
    )
    return agent_id


def _insert_task(engine, suffix):
    task_id = f"{PREFIX}{suffix}"
    create_task(engine, "feature", f"test {suffix}", PROJECT, task_id=task_id)
    engine.execute(
        "UPDATE tasks SET phase = 'fix', status = 'IN_PROGRESS' "
        "WHERE task_id = %s", (task_id,))
    return task_id


def test_agent_process_live_checks_pid_and_harness(monkeypatch):
    monkeypatch.setattr(roles, "pid_alive", lambda pid: pid == 1234)
    monkeypatch.setattr(roles, "proc_cmdline", lambda pid: "codex.exe")
    assert roles.agent_process_live({"pid": 1234, "harness": "codex"})
    assert not roles.agent_process_live({"pid": 1234, "harness": "claude"})
    assert not roles.agent_process_live({"pid": 1234, "harness": "eval"})
    assert not roles.agent_process_live({"pid": None, "harness": "codex"})


def test_agent_live_uses_heartbeat_worklog_and_process(monkeypatch):
    now = 1_000_000
    monkeypatch.setattr(
        roles, "agent_process_live", lambda row: row.get("pid") == 99
    )
    assert roles.agent_live({"last_heartbeat": now - 60, "pid": 1}, now=now)
    assert roles.agent_live(
        {"last_heartbeat": now - 7200, "pid": 99, "node_id": NODE},
        now=now, local_node_id=NODE,
    )
    assert roles.agent_live(
        {"last_heartbeat": now - 7200, "pid": 1, "node_id": NODE},
        now=now, worklog_at=now - 60, local_node_id=NODE,
    )
    assert not roles.agent_live(
        {"last_heartbeat": now - 7200, "pid": 1, "node_id": NODE},
        now=now, local_node_id=NODE,
    )
    assert not roles.agent_live(
        {"last_heartbeat": now - 7200, "pid": 99, "node_id": "remote"},
        now=now, local_node_id=NODE,
    )


@requires_db
def test_live_waiting_plane_is_not_cleared(engine, monkeypatch):
    now = now_epoch()
    stale = now - 7200
    plane = _insert_agent(engine, "plane", "plane", pid=424242,
                          last_heartbeat=stale)
    worklog_worker = _insert_agent(engine, "worklog-worker", "worker",
                                    pid=424247, last_heartbeat=stale)
    dead_worker = _insert_agent(engine, "dead-worker", "worker", pid=424243,
                                last_heartbeat=stale)
    dead_plane = _insert_agent(engine, "dead-plane", "plane", pid=424244,
                               last_heartbeat=stale)
    engine.execute(
        "INSERT INTO worklog (task_id, agent_id, entry, created_at) "
        "VALUES (NULL, %s, %s, %s)",
        (worklog_worker, "still working", now),
    )
    live_pids = {424242}
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) in live_pids,
    )

    cleared = clear_dead_agents(engine, now=now, node_id=NODE)

    assert plane not in cleared
    assert worklog_worker not in cleared
    assert dead_worker in cleared
    assert dead_plane in cleared
    assert engine.fetchone(
        "SELECT 1 AS ok FROM agents WHERE agent_id = %s", (plane,)) is not None
    assert engine.fetchone(
        "SELECT 1 AS ok FROM notices WHERE body::text LIKE %s",
        (f"%{plane}%",)) is None


@requires_db
def test_liveness_reports_process_live_waiting_plane(engine, monkeypatch):
    now = now_epoch()
    stale = now - 7200
    live_id = _insert_agent(
        engine, "codex:424245:codex", "plane", pid=424245,
        last_heartbeat=stale, harness="codex",
    )
    dead_id = _insert_agent(
        engine, "codex:424246:codex", "plane", pid=424246,
        last_heartbeat=stale, harness="codex",
    )
    live_pids = {424245}
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) in live_pids,
    )
    monkeypatch.setattr(
        worker, "pid_alive", lambda pid: int(pid) in live_pids
    )

    live = worker.liveness(engine, agent_id=live_id, caller_id=live_id)
    assert live["agents"][0]["live"] is True
    assert live["agents"][0]["pid_dead"] is False
    dead = worker.liveness(engine, agent_id=dead_id, caller_id=live_id)
    assert dead["agents"][0]["live"] is False
    assert dead["agents"][0]["pid_dead"] is True


@requires_db
def test_process_live_worker_is_not_claim_stale(engine, monkeypatch):
    now = now_epoch()
    stale = now - 7200
    live_id = _insert_agent(engine, "live-worker", "worker", pid=424247,
                            last_heartbeat=stale)
    dead_id = _insert_agent(engine, "dead-claim-worker", "worker", pid=424248,
                            last_heartbeat=stale)
    live_pids = {424247}
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) in live_pids,
    )

    assert worker._worker_stale(engine, live_id, 30) is False
    assert plane._worker_is_live(engine, live_id, 30) is True
    assert worker._worker_stale(engine, dead_id, 30) is True
    assert plane._worker_is_live(engine, dead_id, 30) is False


@requires_db
def test_live_claim_and_pause_keep_process_live_worker(engine, monkeypatch):
    now = now_epoch()
    stale = now - 7200
    live_id = _insert_agent(engine, "claim-live", "worker", pid=424249,
                            last_heartbeat=stale)
    dead_id = _insert_agent(engine, "claim-dead", "worker", pid=424250,
                            last_heartbeat=stale)
    task_id = _insert_task(engine, "park")
    engine.execute(
        """INSERT INTO claims (task_id, worker_id, phase, status, created_at)
           VALUES (%s, %s, 'fix', 'DECLARED', %s)""",
        (task_id, live_id, now),
    )
    live_pids = {424249}
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) in live_pids,
    )
    claim = live_claim(engine, task_id)
    assert claim is not None and claim["worker_id"] == live_id

    set_node_paused(engine, NODE, True, "human")
    status = pause_status(engine, NODE)
    states = {a["agent_id"]: a["state"] for a in status["agents"]}
    assert states[live_id] == "working"
    assert states[dead_id] == "stale"
    assert status["clean"] is False

    monkeypatch.setattr(roles, "agent_process_live", lambda row: False)
    assert live_claim(engine, task_id) is None


@requires_db
def test_board_living_workers_uses_process_live(engine, monkeypatch):
    now = now_epoch()
    worker_id = _insert_agent(engine, "board-worker", "worker", pid=424251,
                              last_heartbeat=now - 7200, harness="claude")
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) == 424251,
    )
    living = {row["agent_id"] for row in board._living_workers(engine)}
    assert worker_id in living


@requires_db
def test_fix_routing_accepts_process_live_waiting_worker(engine, monkeypatch):
    now = now_epoch()
    task_id = _insert_task(engine, "routing")
    live_id = _insert_agent(engine, "routed-live", "worker", pid=424252,
                            last_heartbeat=now - 7200)
    dead_id = _insert_agent(engine, "routed-dead", "worker", pid=424253,
                            last_heartbeat=now - 7200)
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) == 424252,
    )
    with pytest.raises(ValueError, match="no fresh heartbeat"):
        fill_decision(engine, task_id, "fix-routing", "routed",
                      release=True, routed_to=dead_id)
    ok = fill_decision(engine, task_id, "fix-routing", "routed",
                       release=True, routed_to=live_id)
    assert ok["status"] == "RELEASED"


@requires_db
def test_guard_role_resolution_keeps_process_live_worker(engine, monkeypatch):
    now = now_epoch()
    _insert_agent(engine, "guard-worker", "worker", pid=424254,
                  last_heartbeat=now - 7200, harness="claude")
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) == 424254,
    )
    assert resolve_role(engine, 424254, "claude")[0] == "worker"


@requires_db
def test_plane_uniqueness_blocks_while_waiting_plane_live(engine, monkeypatch):
    now = now_epoch()
    _insert_agent(engine, "unique-plane", "plane", pid=424255,
                  last_heartbeat=now - 7200)
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) == 424255,
    )
    with pytest.raises(roles.RoleError, match="already claimed by live plane"):
        roles.declare_role(
            engine, "plane", pid=424256, harness="codex",
            node_id=NODE, project_id=PROJECT,
        )


class _FakeRunner:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")


@requires_db
def test_codex_wake_still_reaches_waiting_plane_with_stale_heartbeat(
    engine, monkeypatch
):
    now = now_epoch()
    plane = _insert_agent(engine, "waiting-plane", "plane", pid=424245,
                          last_heartbeat=now - 7200, session_id="sess-fix2")
    dead_plane = _insert_agent(engine, "wake-dead-plane", "plane", pid=424246,
                               last_heartbeat=now - 7200, session_id="sess-dead")
    engine.execute(
        """INSERT INTO notices (task_id, recipient_role, notice_type, body,
                                is_pending, created_at)
           VALUES (NULL, 'plane', 'artifact_submitted_awaiting_review',
                   %s, true, %s)""",
        (f'{{"mark": "{PREFIX}wake"}}', now),
    )
    live_pids = {424245}
    monkeypatch.setattr(
        roles, "agent_process_live",
        lambda row: int(row.get("pid") or 0) in live_pids,
    )
    monkeypatch.setattr(
        "workflow_app.codex_wake._codex_binary", lambda _engine: "codex")
    runner = _FakeRunner()

    results = queue_codex_wakes(engine, NODE, runner=runner, now=now)

    assert [r["agent_id"] for r in results] == [plane]
    assert results[0]["queued"] is True
    assert dead_plane not in [r["agent_id"] for r in results]
    assert runner.calls[0][1:] == [
        "queue", "--thread", "sess-fix2", "--message",
        "workflow wake: pull get_notices and get_inbox, act on pending "
        "(incl. recording any finished review-subagent verdict and "
        "routing/submitting any missing required artifact on a "
        "WAITING_FOR_REVIEW task; ETA wake point due => check the "
        "awaited result, extend heartbeat eta_seconds if still running), "
        "ack what you acted on",
    ]
