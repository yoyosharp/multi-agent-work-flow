"""Health, status, metrics — and the plane-side watcher state machine.

Phase 6. The app's health is watched, app-down is handled, liveness is
tracked.

- health_check: any agent/node may call it. Returns app + DB alive, last
  sync, queue depth (pending notices + HELD inbox). The check itself is the
  proof the DB is reachable — the engine is live, so the query runs.
- status: the operator's live counts (tasks by status, agents by role,
  pending notices, HELD decisions, HELD inbox entries) — the same counts
  the board's /status page renders.
- metrics: token / phase / gate metrics computed from the DB (claims,
  reviews, decisions, tasks, the audit trail). Nothing writes to the
  metrics table yet, so the recorded section is empty and token accounting
  is reported as not yet recorded — the harness transcript stays ground
  truth for totals (Layer 7), the app's per-tool-call accounting is
  attribution/estimate when it lands.

The watcher is plane-side, hard-coded in the plane's instructions (the
template, updated by migration 0005) — not a tool, and never a server-side
registration, which would die with the server. `watcher_step` is the
state machine the procedure follows, as a pure function so it is testable:
3 consecutive failed health checks declare the server down (a failed MCP
call counts as one); on recovery the agents re-register via register_agent
and resume heartbeats, the plane re-reads state before resuming claims or
transitions; once live and re-registration succeeds the watcher stops; it
starts again after 3 consecutive failed checks. Ladder discipline while
active: HOT on a state change, step down after BACKOFF_AFTER 3 no-change
checks. Decision #5's per-feature fallback stays open — this is the
settled part only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from workflow_app.db import Engine, epoch_to_iso
from workflow_app.roles import require_role
from workflow_app.tools import _serialise

Ladder = Literal["HOT", "WATCH", "IDLE"]
Action = Literal["none", "declared_down", "reregister", "stop"]


# ---------------------------------------------------------------------------
# health_check / status / metrics
# ---------------------------------------------------------------------------


def health_check(engine: Engine) -> dict[str, Any]:
    """Server health: app + DB alive, last sync, queue depth.

    Any agent/node may call it — no role requirement. `last_sync` is the
    latest audit-trail write (the last time the app recorded workflow
    activity); None when the audit trail is empty. The DB is alive because
    this query ran; the app is alive because the tool is executing.
    """
    last = engine.fetchone(
        "SELECT MAX(created_at) AS at FROM audit_trail"
    )
    pending = engine.fetchone(
        "SELECT COUNT(*) AS n FROM notices WHERE is_pending"
    )
    held_inbox = engine.fetchone(
        "SELECT COUNT(*) AS n FROM inbox WHERE status = 'HELD'"
    )
    # Node pause rides the poll agents already make: a plane checking
    # health learns its node is paused (heartbeat carries it too).
    paused_nodes = [
        row["node_id"] for row in engine.fetchall(
            "SELECT node_id FROM nodes WHERE paused ORDER BY node_id")
    ]
    return {
        "app": "ok",
        "db": "ok",
        "paused_nodes": paused_nodes,
        "last_sync": epoch_to_iso(last["at"]) if last and last.get("at") is not None else None,
        "queue_depth": {
            "pending_notices": pending["n"],
            "held_inbox": held_inbox["n"],
        },
    }


def status(engine: Engine, agent_id: str | None = None) -> dict[str, Any]:
    """Live counts: tasks by status, agents by role, pending notices, HELD
    decisions, HELD inbox entries. The operator's view (plane-only)."""
    require_role(engine, agent_id, "plane")
    by_status = engine.fetchall(
        "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status ORDER BY status"
    )
    agents = engine.fetchall(
        "SELECT role, COUNT(*) AS n FROM agents GROUP BY role ORDER BY role"
    )
    pending = engine.fetchone(
        "SELECT COUNT(*) AS n FROM notices WHERE is_pending"
    )
    held = engine.fetchone(
        "SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD'"
    )
    held_inbox = engine.fetchone(
        "SELECT COUNT(*) AS n FROM inbox WHERE status = 'HELD'"
    )
    return _serialise({
        "tasks_by_status": {row["status"]: row["n"] for row in by_status},
        "agents_by_role": {row["role"]: row["n"] for row in agents},
        "pending_notices": pending["n"],
        "held_decisions": held["n"],
        "held_inbox": held_inbox["n"],
    })


def metrics(engine: Engine, agent_id: str | None = None) -> dict[str, Any]:
    """Token / phase / gate metrics, computed from the DB.

    Claims (granted / denied / stale), reviews by verdict, decisions by
    gate + verdict and by release state, tasks by status and by phase, the
    audit-trail size. `recorded` carries any rows already in the metrics
    table (none yet — nothing writes there). Token accounting is not yet
    recorded: no tool writes per-call token counts, so there is nothing to
    attribute; the harness transcript stays ground truth for totals.
    The operator's view (plane-only)."""
    require_role(engine, agent_id, "plane")
    claims = engine.fetchall(
        "SELECT status, COUNT(*) AS n FROM claims GROUP BY status ORDER BY status"
    )
    reviews = engine.fetchall(
        "SELECT verdict, COUNT(*) AS n FROM reviews GROUP BY verdict ORDER BY verdict"
    )
    decisions = engine.fetchall(
        """SELECT gate, verdict, status, COUNT(*) AS n FROM decisions
           GROUP BY gate, verdict, status ORDER BY gate, verdict, status"""
    )
    tasks_by_status = engine.fetchall(
        "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status ORDER BY status"
    )
    tasks_by_phase = engine.fetchall(
        "SELECT phase, COUNT(*) AS n FROM tasks GROUP BY phase ORDER BY phase"
    )
    audit = engine.fetchone("SELECT COUNT(*) AS n FROM audit_trail")
    recorded = engine.fetchall(
        """SELECT metric_id, task_id, phase, metric_name, metric_value, created_at
           FROM metrics ORDER BY created_at DESC LIMIT 100"""
    )
    return _serialise({
        "claims_by_status": {row["status"]: row["n"] for row in claims},
        "reviews_by_verdict": {row["verdict"]: row["n"] for row in reviews},
        "decisions": [
            {"gate": row["gate"], "verdict": row["verdict"],
             "status": row["status"], "n": row["n"]}
            for row in decisions
        ],
        "tasks_by_status": {row["status"]: row["n"] for row in tasks_by_status},
        "tasks_by_phase": {row["phase"]: row["n"] for row in tasks_by_phase},
        "audit_trail_rows": audit["n"],
        "recorded": recorded,
        "token_accounting": (
            "not yet recorded — no tool writes per-call token counts; "
            "the harness transcript stays ground truth for totals"
        ),
    })


# ---------------------------------------------------------------------------
# The watcher state machine (pure — the plane's procedure, testable)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WatcherState:
    """One watcher cycle's state.

    consecutive_failures: failed health checks in a row (a failed MCP call
        counts as one). server_down: the server has been declared down.
    watcher_active: the watcher is running its schedule (it stops once the
        server is back live and re-registration succeeds). ladder: the
        check cadence — HOT on a state change, stepping down after
        BACKOFF_AFTER no-change checks. no_change_checks: successful checks
        with no state change since the last step-down.
    """

    consecutive_failures: int = 0
    server_down: bool = False
    watcher_active: bool = False
    ladder: Ladder = "WATCH"
    no_change_checks: int = 0


def _step_down(ladder: Ladder) -> Ladder:
    return {"HOT": "WATCH", "WATCH": "IDLE", "IDLE": "IDLE"}[ladder]


def watcher_step(
    state: WatcherState,
    check_ok: bool,
    reregistered: bool = False,
    fail_threshold: int = 3,
    backoff_after: int = 3,
) -> tuple[WatcherState, Action]:
    """One watcher cycle. Returns the new state and the action to take.

    - A failed check: consecutive failures + 1, ladder HOT (a state
      change), no-change count reset. At `fail_threshold` consecutive
      failures the server is declared down (the watcher becomes active,
      all nodes go stale) — action "declared_down".
    - A successful check while the server is down: the server is back —
      action "reregister" (running agents re-register via register_agent
      and resume heartbeats; the plane re-reads state before resuming
      claims or transitions). When re-registration succeeds
      (reregistered=True) the watcher stops — action "stop".
    - A successful check while the server is live: no-change count + 1;
      after `backoff_after` no-change checks the ladder steps down one
      level. Action "none".
    """
    if not check_ok:
        failures = state.consecutive_failures + 1
        if failures >= fail_threshold and not state.server_down:
            return (
                WatcherState(
                    consecutive_failures=failures,
                    server_down=True,
                    watcher_active=True,
                    ladder="HOT",
                    no_change_checks=0,
                ),
                "declared_down",
            )
        return (
            WatcherState(
                consecutive_failures=failures,
                server_down=state.server_down,
                watcher_active=state.watcher_active,
                ladder="HOT",
                no_change_checks=0,
            ),
            "none",
        )
    if state.server_down:
        if reregistered:
            return (
                WatcherState(
                    consecutive_failures=0,
                    server_down=False,
                    watcher_active=False,
                    ladder="WATCH",
                    no_change_checks=0,
                ),
                "stop",
            )
        return (
            WatcherState(
                consecutive_failures=0,
                server_down=True,
                watcher_active=True,
                ladder=state.ladder,
                no_change_checks=0,
            ),
            "reregister",
        )
    no_change = state.no_change_checks + 1
    if no_change >= backoff_after:
        return (
            WatcherState(
                consecutive_failures=0,
                server_down=False,
                watcher_active=state.watcher_active,
                ladder=_step_down(state.ladder),
                no_change_checks=0,
            ),
            "none",
        )
    return (
        WatcherState(
            consecutive_failures=0,
            server_down=False,
            watcher_active=state.watcher_active,
            ladder=state.ladder,
            no_change_checks=no_change,
        ),
        "none",
    )
