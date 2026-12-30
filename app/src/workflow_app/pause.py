"""Node pause — pause everything on a node cleanly (v7.0.5 fix).

One mechanism, two triggers (board/CLI/`/shutdown`, and resume): the
pause flag lives on the nodes row, so it survives a daemon restart —
update-then-boot comes back still paused until the human releases it.
Agents see ``node_paused`` on heartbeat / health_check, finish the
current step, write handoff state, report held
(``heartbeat(held=true)`` -> ``agents.held_at``) and drop to the IDLE
ladder cap. Board/CLI show per-agent working / held / stale so the
human knows when it is safe to update or shut the machine down.

Enforcement sits in the tools, not just template prose: while a node
is paused, claim / transition / spawn from agents on that node are
refused with an error naming the pause, so a confused agent cannot
start new work mid-update. Reads, heartbeat, held reports, acks and
finishing-step writes (submit_artifact / log_work) stay open — the
wind-down must be able to record itself. Human board actions (gate
fill, park/resume task, slot fill) are never refused; helper binding
is unaffected (helpers are the maintenance path, not paused work).
"""

from __future__ import annotations

import time
from typing import Any, Callable

from workflow_app.audit import record_audit
from workflow_app.db import Engine, epoch_to_iso, now_epoch, use_actor
from workflow_app.roles import agent_live

# Roles that count as pausable work on the node. Helper is excluded:
# binding is unaffected and a helper is how maintenance gets done
# during the pause, not work to wind down.
PAUSABLE_ROLES = ("plane", "worker", "scoper")


def _stale_after_minutes(engine: Engine) -> int:
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' "
        "AND config_key = 'ladder.stale_after'")
    try:
        return int(row["config_value"]) if row is not None else 30
    except (TypeError, ValueError):
        return 30


def node_pause_state(engine: Engine, node_id: str | None) -> dict[str, Any]:
    """The node's pause state. An unknown/absent node is not paused."""
    if not node_id:
        return {"node_id": node_id, "paused": False,
                "paused_at": None, "paused_by": None}
    row = engine.fetchone(
        "SELECT node_id, paused, paused_at, paused_by FROM nodes "
        "WHERE node_id = %s", (node_id,))
    if row is None:
        return {"node_id": node_id, "paused": False,
                "paused_at": None, "paused_by": None}
    return {
        "node_id": row["node_id"],
        "paused": bool(row.get("paused")),
        "paused_at": (epoch_to_iso(row["paused_at"])
                      if row.get("paused_at") is not None else None),
        "paused_by": row.get("paused_by"),
    }


def is_node_paused(engine: Engine, node_id: str | None) -> bool:
    return node_pause_state(engine, node_id)["paused"]


def agent_node_id(engine: Engine, agent_id: str | None) -> str | None:
    """The node an agent runs on, from its registration row."""
    if not agent_id:
        return None
    row = engine.fetchone(
        "SELECT node_id FROM agents WHERE agent_id = %s", (agent_id,))
    return row.get("node_id") if row is not None else None


def require_not_paused(engine: Engine, node_id: str | None,
                       action: str) -> None:
    """Refuse ``action`` while the node is paused, naming the pause."""
    state = node_pause_state(engine, node_id)
    if state["paused"]:
        raise ValueError(
            f"node {node_id!r} is paused (since {state['paused_at']}, "
            f"by {state['paused_by']}) — {action} is refused while the "
            "node is paused; finish the current step, report held with "
            "heartbeat(held=true), and wait for resume "
            "(board / `workflow-app pause --resume`)"
        )


def require_agent_not_paused(engine: Engine, agent_id: str | None,
                             action: str) -> None:
    """require_not_paused for the node the calling agent runs on."""
    require_not_paused(engine, agent_node_id(engine, agent_id), action)


def set_node_paused(engine: Engine, node_id: str, paused: bool,
                    actor: str) -> dict[str, Any]:
    """Set or clear the node's pause flag. Returns the pause status.

    Resume clears every held report on the node — a held stamp from
    before the resume must not read as held in the next pause.
    """
    if not node_id:
        raise ValueError("node pause needs a node_id (install first)")
    use_actor(actor)
    now = now_epoch()
    with engine.transaction():
        engine.execute(
            """INSERT INTO nodes (node_id, created_at, paused, paused_at,
                                  paused_by)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (node_id) DO UPDATE
               SET paused = EXCLUDED.paused,
                   paused_at = EXCLUDED.paused_at,
                   paused_by = EXCLUDED.paused_by""",
            (node_id, now, paused, now if paused else None,
             actor if paused else None),
        )
        if not paused:
            engine.execute(
                "UPDATE agents SET held_at = NULL WHERE node_id = %s",
                (node_id,))
        record_audit(engine, "node", node_id,
                     "pause:set" if paused else "pause:resume", actor)
    return pause_status(engine, node_id)


def pause_status(engine: Engine, node_id: str | None) -> dict[str, Any]:
    """Pause state + per-agent working / held / stale on the node.

    Stale = no fresh heartbeat or worklog within ladder.stale_after and
    no live harness process (the agent is gone or asleep past the cap;
    either way it is not blocking a clean shutdown). Held = reported
    held after the pause was set. Working = living and not yet held.
    ``clean`` = paused and no living agent still working — safe to
    update / shut down.
    """
    state = node_pause_state(engine, node_id)
    stale_after = _stale_after_minutes(engine)
    now = now_epoch()
    agents: list[dict[str, Any]] = []
    if node_id:
        rows = engine.fetchall(
            """SELECT a.agent_id, a.role, a.task_id, a.pid, a.harness,
                      a.node_id, a.last_heartbeat, a.held_at,
                      (SELECT MAX(w.created_at) FROM worklog w
                       WHERE w.agent_id = a.agent_id) AS last_worklog
               FROM agents a
               WHERE a.node_id = %s AND a.role = ANY(%s)
               ORDER BY a.role, a.agent_id""",
            (node_id, list(PAUSABLE_ROLES)),
        )
        for row in rows:
            hb = row.get("last_heartbeat")
            if not agent_live(
                row, now=now, stale_after=stale_after,
                worklog_at=row.get("last_worklog"),
                local_node_id=node_id,
            ):
                agent_state = "stale"
            elif row.get("held_at") is not None:
                agent_state = "held"
            else:
                agent_state = "working"
            agents.append({
                "agent_id": row["agent_id"],
                "role": row.get("role"),
                "task_id": row.get("task_id"),
                "pid": row.get("pid"),
                "harness": row.get("harness"),
                "state": agent_state,
                "last_heartbeat": (epoch_to_iso(hb) if hb is not None
                                   else None),
                "held_at": (epoch_to_iso(row["held_at"])
                            if row.get("held_at") is not None else None),
            })
    counts = {"working": 0, "held": 0, "stale": 0}
    for agent in agents:
        counts[agent["state"]] += 1
    return {
        **state,
        "agents": agents,
        "counts": counts,
        "clean": bool(state["paused"] and counts["working"] == 0),
    }


def wait_for_held(
    engine: Engine,
    node_id: str,
    timeout_seconds: float = 300,
    poll_interval_seconds: float = 5,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Block until every living agent on the node reports held (or goes
    stale), or the timeout runs out. Returns the final pause status
    plus ``timed_out``. The sleep/clock seams keep it unit-testable.
    """
    deadline = clock() + timeout_seconds
    while True:
        status = pause_status(engine, node_id)
        if status["clean"]:
            return {**status, "timed_out": False}
        remaining = deadline - clock()
        if remaining <= 0:
            return {**status, "timed_out": True}
        sleep(min(poll_interval_seconds, remaining))
