"""Phase 6 tests: health_check / status / metrics, the watcher state
machine, the plane template's watcher procedure, and the liveness atomic
takeover in claim().

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 6 is only verified when they run.

Scratch rows use task/agent ids prefixed `test-phase6-` and are deleted in
finally blocks, so the dev DB is left clean (the audit trail is append-only
by design and keeps its rows).
"""

from __future__ import annotations

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.health import (
    WatcherState,
    health_check,
    metrics,
    status,
    watcher_step,
)
from workflow_app.plane import create_task
from workflow_app.roles import RoleError, declare_role
from workflow_app.worker import claim

PROJECT = "national-asset-income-db"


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


def _ensure_project(engine) -> None:
    engine.execute(
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )


def _cleanup_task(engine, task_id: str) -> None:
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _plane(engine, pid: int) -> str:
    row = declare_role(engine, "plane", pid=pid, harness="test")
    return row["agent_id"]


def _worker(engine, pid: int, task_id: str | None = None) -> str:
    row = declare_role(engine, "worker", task_id=task_id, pid=pid, harness="test")
    return row["agent_id"]


def _make_task(engine, task_id: str, form_id: str = "bugfix") -> dict:
    _ensure_project(engine)
    return create_task(engine, form_id, f"test {task_id}", PROJECT, task_id=task_id)


def _make_stale(engine, agent_id: str) -> None:
    """Age an agent's heartbeat past stale_after (30 min) with no worklog —
    stale by both signals."""
    engine.execute(
        "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
        (now_epoch() - 2 * 3600, agent_id),
    )


@requires_db
def test_health_check_returns_app_db_and_queue_depth() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase6-health")
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body)
               VALUES (%s, 'plane', 'test', '{}')""",
            ("test-phase6-health",),
        )
        result = health_check(engine)
        assert result["app"] == "ok" and result["db"] == "ok"
        assert result["queue_depth"]["pending_notices"] >= 1
        assert result["queue_depth"]["held_inbox"] >= 0
        # last_sync is the latest audit-trail write (or None on an empty trail).
        assert result["last_sync"] is None or isinstance(result["last_sync"], str)
    finally:
        _cleanup_task(engine, "test-phase6-health")
        engine.close()


@requires_db
def test_status_scoped_and_metrics_plane_only() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase6-metrics")
        engine.execute("UPDATE tasks SET phase = 'impl' WHERE task_id = %s",
                       ("test-phase6-metrics",))
        worker_id = _worker(engine, pid=969001, task_id="test-phase6-metrics")
        claim(engine, "test-phase6-metrics", "impl", ["impl"], "test",
              agent_id=worker_id)
        plane_id = _plane(engine, pid=969002)
        result = status(engine, agent_id=plane_id)
        assert result["tasks_by_status"].get("PLANNED", 0) >= 1
        assert result["agents_by_role"].get("worker", 0) >= 1
        assert result["held_decisions"] >= 0 and result["held_inbox"] >= 0
        counted = metrics(engine, agent_id=plane_id)
        assert counted["claims_by_status"].get("DECLARED", 0) >= 1
        assert counted["tasks_by_status"].get("PLANNED", 0) >= 1
        assert counted["audit_trail_rows"] >= 1
        assert counted["recorded"] == []
        assert "not yet recorded" in counted["token_accounting"]
        # A worker reads task-scoped status (own task only); metrics
        # stays the plane operator view.
        worker_status = status(engine, agent_id=worker_id)
        assert worker_status["task_id"] == "test-phase6-metrics"
        assert sum(worker_status["tasks_by_status"].values()) == 1
        with pytest.raises(RoleError, match="may not call this tool"):
            metrics(engine, agent_id=worker_id)
    finally:
        _cleanup_task(engine, "test-phase6-metrics")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


def test_watcher_step_declares_down_after_three_failures() -> None:
    state = WatcherState()
    state, action = watcher_step(state, check_ok=False)
    assert action == "none" and state.consecutive_failures == 1
    assert state.ladder == "HOT" and not state.server_down
    state, action = watcher_step(state, check_ok=False)
    assert action == "none" and state.consecutive_failures == 2
    state, action = watcher_step(state, check_ok=False)
    assert action == "declared_down"
    assert state.server_down and state.watcher_active
    assert state.consecutive_failures == 3 and state.ladder == "HOT"
    # A fourth failure while down: still down, no new action.
    state, action = watcher_step(state, check_ok=False)
    assert action == "none" and state.server_down and state.watcher_active
    # The server is back: re-register first, then the watcher stops.
    state, action = watcher_step(state, check_ok=True)
    assert action == "reregister" and state.server_down and state.watcher_active
    state, action = watcher_step(state, check_ok=True, reregistered=True)
    assert action == "stop"
    assert not state.server_down and not state.watcher_active
    assert state.ladder == "WATCH" and state.consecutive_failures == 0


def test_watcher_step_steps_down_after_no_change_checks() -> None:
    state = WatcherState(ladder="HOT")
    state, action = watcher_step(state, check_ok=True)
    assert action == "none" and state.ladder == "HOT" and state.no_change_checks == 1
    state, action = watcher_step(state, check_ok=True)
    assert state.no_change_checks == 2
    state, action = watcher_step(state, check_ok=True)
    assert state.ladder == "WATCH" and state.no_change_checks == 0
    state, action = watcher_step(state, check_ok=True)
    state, action = watcher_step(state, check_ok=True)
    state, action = watcher_step(state, check_ok=True)
    assert state.ladder == "IDLE"
    # A failure resets the no-change count and goes HOT at once.
    state, action = watcher_step(state, check_ok=False)
    assert state.ladder == "HOT" and state.no_change_checks == 0
    assert state.consecutive_failures == 1


@requires_db
def test_plane_template_carries_the_watcher_procedure() -> None:
    engine = connect(load_config().db_dsn)
    try:
        row = engine.fetchone(
            "SELECT template FROM agent_roles WHERE name = 'plane'"
        )
        assert row is not None
        assert "Watcher (plane-side" in row["template"]
        assert "3 consecutive failed health checks" in row["template"]
        assert "register_agent" in row["template"]
        assert "the watcher stops" in row["template"]
        # The assembled plane instruction carries it too.
        from workflow_app.assembly import compose_assembled_instruction

        assembled = compose_assembled_instruction(engine, "plane")
        assert "Watcher (plane-side" in assembled
    finally:
        engine.close()


@requires_db
def test_claim_takeover_for_a_stale_worker() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase6-takeover")
        engine.execute("UPDATE tasks SET phase = 'impl' WHERE task_id = %s",
                       ("test-phase6-takeover",))
        dead_id = _worker(engine, pid=969003, task_id="test-phase6-takeover")
        first = claim(engine, "test-phase6-takeover", "impl", ["impl"],
                      "first worker", agent_id=dead_id)
        assert first["granted"] is True
        # A live worker's claim is still blocked.
        live_id = _worker(engine, pid=969004, task_id="test-phase6-takeover")
        denied = claim(engine, "test-phase6-takeover", "impl", ["impl"],
                       "second worker", agent_id=live_id)
        assert denied["granted"] is False and denied["status"] == "DENIED"
        # The first worker goes stale by both signals (no heartbeat, no
        # worklog within stale_after) — the second worker's claim is granted
        # and the first claim goes STALE.
        _make_stale(engine, dead_id)
        taken = claim(engine, "test-phase6-takeover", "impl", ["impl"],
                      "replacement worker", agent_id=live_id)
        assert taken["granted"] is True and taken["status"] == "DECLARED"
        old = engine.fetchone(
            "SELECT status FROM claims WHERE claim_id = %s", (first["claim_id"],)
        )
        assert old is not None and old["status"] == "STALE"
    finally:
        _cleanup_task(engine, "test-phase6-takeover")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_claim_takeover_for_a_stale_token_overlap() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase6-overlap")
        engine.execute("UPDATE tasks SET phase = 'impl' WHERE task_id = %s",
                       ("test-phase6-overlap",))
        dead_id = _worker(engine, pid=969005, task_id="test-phase6-overlap")
        # A holding claim on another phase of the same task, with tokens
        # that overlap the new claim (constructed directly — transition
        # releases the previous phase's claims, so this path is defensive).
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status, reason)
               VALUES (%s, %s, 'fix', '["impl"]', 'DECLARED', 'stale holder')""",
            ("test-phase6-overlap", dead_id),
        )
        live_id = _worker(engine, pid=969006, task_id="test-phase6-overlap")
        denied = claim(engine, "test-phase6-overlap", "impl", ["impl"],
                       "live worker", agent_id=live_id)
        assert denied["granted"] is False
        _make_stale(engine, dead_id)
        taken = claim(engine, "test-phase6-overlap", "impl", ["impl"],
                      "replacement worker", agent_id=live_id)
        assert taken["granted"] is True
        stale = engine.fetchone(
            "SELECT status FROM claims WHERE task_id = %s AND phase = 'fix'",
            ("test-phase6-overlap",),
        )
        assert stale is not None and stale["status"] == "STALE"
    finally:
        _cleanup_task(engine, "test-phase6-overlap")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()
