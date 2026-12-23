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

from workflow_app.db import Engine, epoch_to_iso, now_epoch
from workflow_app.roles import TASK_SCOPED_ROLES, caller_project_id, caller_scope, require_role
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


def _scoped(declared: str | None) -> tuple[str, str, list[Any]]:
    """(task-table WHERE, task_id-table WHERE, params) for status/metrics.

    Declared caller: tasks of its project; task_id-carrying tables joined
    to those tasks, with task_id IS NULL rows still counted for
    notices/inbox (they stay visible — ruling point B) via the caller
    passing include_null. Unscoped caller: global counts, as before.
    """
    if declared is None:
        return "1 = 1", "1 = 1", []
    return (
        "project_id = %s",
        "task_id IN (SELECT task_id FROM tasks WHERE project_id = %s)",
        [declared],
    )


def status(engine: Engine, agent_id: str | None = None) -> dict[str, Any]:
    """Live counts: tasks by status, agents by role, pending notices, HELD
    decisions, HELD inbox entries. Plane: scoped to the declared
    project (project_id names the scope; None = global). Worker/
    reviewer: own declared task + NULL-task global rows (task_id
    names the scope). Helper: exempt, global."""
    # Plane: project scope (unchanged). Worker/reviewer: own declared
    # task + NULL-task global rows only. Helper: exempt (global).
    require_role(engine, agent_id, "plane", "worker", "reviewer", "helper")
    scope = caller_scope(engine, agent_id)
    declared = caller_project_id(engine, agent_id)
    if scope["role"] in TASK_SCOPED_ROLES:
        own = scope["task_id"]
        task_where = "task_id = %s" if own else "1 = 0"
        join_where = "task_id = %s" if own else "1 = 0"
        params = [own] if own else []
        null_ok = " OR task_id IS NULL"
        # agents_by_role below reuses task_where against agents (which
        # also carries task_id) — own-task agents only.
    else:
        task_where, join_where, params = _scoped(declared)
        null_ok = " OR task_id IS NULL" if declared is not None else ""
    by_status = engine.fetchall(
        f"SELECT status, COUNT(*) AS n FROM tasks WHERE {task_where} "
        "GROUP BY status ORDER BY status",
        params,
    )
    agents = engine.fetchall(
        f"SELECT role, COUNT(*) AS n FROM agents WHERE {task_where} "
        "GROUP BY role ORDER BY role",
        params,
    )
    pending = engine.fetchone(
        f"SELECT COUNT(*) AS n FROM notices WHERE is_pending "
        f"AND ({join_where}{null_ok})",
        params,
    )
    held = engine.fetchone(
        f"SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD' "
        f"AND ({join_where})",
        params,
    )
    held_inbox = engine.fetchone(
        f"SELECT COUNT(*) AS n FROM inbox WHERE status = 'HELD' "
        f"AND ({join_where}{null_ok})",
        params,
    )
    # Per-agent heartbeat age (B7): the plane tick reads worker
    # liveness from status, never from transcript mtime. Agent scope:
    # worker/reviewer rows carry a task, not a project, so a declared
    # plane sees its project agents plus agents on its project's tasks.
    if scope["role"] in TASK_SCOPED_ROLES:
        agent_where, agent_params = task_where, params
    elif declared is not None:
        agent_where = ("project_id = %s OR task_id IN "
                       "(SELECT task_id FROM tasks WHERE project_id = %s)")
        agent_params = [declared, declared]
    else:
        agent_where, agent_params = "1 = 1", []
    now = now_epoch()
    agent_rows = engine.fetchall(
        f"""SELECT agent_id, role, task_id, node_id, last_heartbeat
            FROM agents WHERE {agent_where}
            ORDER BY role, agent_id""",
        agent_params,
    )
    return _serialise({
        "project_id": declared,
        "task_id": scope["task_id"] if scope["role"] in TASK_SCOPED_ROLES else None,
        "tasks_by_status": {row["status"]: row["n"] for row in by_status},
        "agents_by_role": {row["role"]: row["n"] for row in agents},
        "agents": [
            {
                "agent_id": row["agent_id"],
                "role": row["role"],
                "task_id": row.get("task_id"),
                "node_id": row.get("node_id"),
                "last_heartbeat": (
                    epoch_to_iso(row["last_heartbeat"])
                    if row.get("last_heartbeat") is not None else None
                ),
                "heartbeat_age_seconds": (
                    now - row["last_heartbeat"]
                    if row.get("last_heartbeat") is not None else None
                ),
            }
            for row in agent_rows
        ],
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
    declared = caller_project_id(engine, agent_id)
    task_where, join_where, params = _scoped(declared)
    claims = engine.fetchall(
        f"SELECT status, COUNT(*) AS n FROM claims WHERE {join_where} "
        "GROUP BY status ORDER BY status",
        params,
    )
    reviews = engine.fetchall(
        f"SELECT verdict, COUNT(*) AS n FROM reviews WHERE {join_where} "
        "GROUP BY verdict ORDER BY verdict",
        params,
    )
    decisions = engine.fetchall(
        f"""SELECT gate, verdict, status, COUNT(*) AS n FROM decisions
           WHERE {join_where}
           GROUP BY gate, verdict, status ORDER BY gate, verdict, status""",
        params,
    )
    tasks_by_status = engine.fetchall(
        f"SELECT status, COUNT(*) AS n FROM tasks WHERE {task_where} "
        "GROUP BY status ORDER BY status",
        params,
    )
    tasks_by_phase = engine.fetchall(
        f"SELECT phase, COUNT(*) AS n FROM tasks WHERE {task_where} "
        "GROUP BY phase ORDER BY phase",
        params,
    )
    if declared is None:
        audit = engine.fetchone("SELECT COUNT(*) AS n FROM audit_trail")
    else:
        # audit_trail has no task_id; scope via task-entity rows of the
        # declared project (other entities are not project-attributable).
        audit = engine.fetchone(
            """SELECT COUNT(*) AS n FROM audit_trail
               WHERE entity = 'task' AND entity_id IN
                   (SELECT task_id FROM tasks WHERE project_id = %s)""",
            (declared,),
        )
    recorded = engine.fetchall(
        f"""SELECT metric_id, task_id, phase, metric_name, metric_value, created_at
           FROM metrics WHERE {join_where}
           ORDER BY created_at DESC LIMIT 100""",
        params,
    )
    return _serialise({
        "project_id": declared,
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
