"""ON_STALE — parked tasks (v7.0.4, design §5.8).

A non-final task with no action for `stale_after_days` (config, global
default 3, project override) is parked: status ON_STALE, phase preserved.
The plane reports parked tasks from the task list and does not verify
their detail on boot, until the human touches them again. Parking is
automatic (one more job in the app heartbeat loop) or manual (board);
both are refused while a claim is live, and final statuses
(DELIVERED / CANCEL) can never park, by hand or by clock.

The idle clock is tasks.last_action_at, set only by real action
(worklog, artifact submit, claim activity, decision activity, human
touch/resume — the call sites call touch_task). Park/resume writes bump
the audit updated_at/updated_by but never last_action_at, so parking
does not reset the clock that parked it and parked tasks sink in the
board list (ordered by last_action_at desc).

Touch = explicit resume, or any human decision action on the task
(gate submit, slot submit on the detail screen). Touch restores the
phase-derived status (decision #14) and stamps last_action_at. Workers
cannot claim a parked task, and plane/worker write tools refuse parked
tasks (require_not_parked) — nothing acts on a parked task until the
human touches it.
"""

from __future__ import annotations

from typing import Any

from workflow_app.audit import record_audit
from workflow_app.db import Engine, epoch_to_iso, now_epoch, parse_json, use_actor
from workflow_app.notices import emit_notice
from workflow_app.roles import agent_live

PARKED_STATUS = "ON_STALE"
FINAL_STATUSES = ("DELIVERED", "CANCEL")
ELIGIBLE_STATUSES = ("PLANNED", "IN_PROGRESS", "IN_REVIEW", "DONE")
HOLDING_CLAIM_STATUSES = ("DECLARED", "EXECUTING")
DEFAULT_STALE_AFTER_DAYS = 3


def _task(engine: Engine, task_id: str) -> dict[str, Any]:
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase,
                  goal, last_action_at
           FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r}")
    return task


def require_not_parked(task: dict[str, Any]) -> None:
    """Refuse a write tool on a parked task (the human touches it first)."""
    if task.get("status") == PARKED_STATUS:
        raise ValueError(
            f"task {task['task_id']!r} is ON_STALE (parked) — the human "
            "must touch it again (resume on the board) before work resumes"
        )


def phase_derived_status(engine: Engine, task: dict[str, Any]) -> str:
    """The status the task's recorded phase declares (decision #14).

    Falls back to IN_PROGRESS when the phase is unknown (an imported
    task can carry a NULL phase): work existed, and resume must land
    somewhere non-final.
    """
    form = engine.fetchone(
        "SELECT phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if form is not None:
        for entry in parse_json(form.get("phases")) or []:
            if entry.get("phase") == task.get("phase") and entry.get("status"):
                return str(entry["status"])
    return "IN_PROGRESS"


def adjudicated_status_update(
    engine: Engine, task_id: str, actor: str | None, via: str
) -> str | None:
    """Adjudication landed: a WAITING_FOR_REVIEW task returns to its
    phase-declared status (7.0.6 forms v2/v3).

    Called from record_review (review-subagent verdict) and _release_row
    (a released human gate decision — the board's Submit) inside the
    caller's transaction. WAITING_FOR_REVIEW is the *await* state a
    worker's artifact submit stamps (worker.submit_artifact); once the
    adjudication is in, that wait is over and the status must say so:
    a work phase (plan/impl/fix/unit-test/smoke-test) returns to
    IN_PROGRESS — verdict adjudicated, awaiting the plane's routing/
    transition. A phase that itself declares WAITING_FOR_REVIEW (the
    *-review and human-approval phases) is a no-op: the leaving
    transition is the move that changes it.

    Conditional UPDATE (guarded on the exact status read, the park_task
    pattern): losing a race is a clean no-op, never an error. Returns
    the new status when it flipped, None otherwise.
    """
    task = _task(engine, task_id)
    if task is None or task["status"] != "WAITING_FOR_REVIEW":
        return None
    derived = phase_derived_status(engine, task)
    if derived == "WAITING_FOR_REVIEW":
        return None
    moved = engine.execute(
        "UPDATE tasks SET status = %s, last_action_at = %s "
        "WHERE task_id = %s AND status = 'WAITING_FOR_REVIEW'",
        (derived, now_epoch(), task_id),
    )
    if not moved:
        return None
    record_audit(engine, "task", task_id,
                 f"status:adjudicated:{via}:WAITING_FOR_REVIEW->{derived}",
                 actor or "system")
    return derived


def _ladder_stale_after_minutes(engine: Engine) -> int:
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' AND config_key = %s",
        ("ladder.stale_after",),
    )
    try:
        return int(row["config_value"]) if row is not None else 30
    except (TypeError, ValueError):
        return 30


def live_claim(engine: Engine, task_id: str) -> dict[str, Any] | None:
    """A holding claim whose worker is live (heartbeat/worklog within
    ladder.stale_after, or a live harness process), or None. A holding
    claim with a dead worker does not block parking — the worker is
    gone, the task is idle."""
    now = now_epoch()
    stale_after = _ladder_stale_after_minutes(engine)
    rows = engine.fetchall(
        """SELECT c.claim_id, c.worker_id, c.phase, c.status,
                  a.pid, a.harness, a.node_id, a.last_heartbeat,
                  (SELECT MAX(w.created_at) FROM worklog w
                   WHERE w.agent_id = a.agent_id) AS last_worklog
           FROM claims c JOIN agents a ON a.agent_id = c.worker_id
           WHERE c.task_id = %s AND c.status = ANY(%s)
           ORDER BY c.claim_id DESC""",
        (task_id, list(HOLDING_CLAIM_STATUSES)),
    )
    for row in rows:
        if agent_live(
            row, now=now, stale_after=stale_after,
            worklog_at=row.get("last_worklog"),
        ):
            return {
                "claim_id": row["claim_id"],
                "worker_id": row["worker_id"],
                "phase": row["phase"],
                "status": row["status"],
            }
    return None


def stale_after_days(engine: Engine, project_id: str | None) -> float:
    """The idle threshold in days: project config row wins over global,
    default 3 (design §5.8)."""
    rows = engine.fetchall(
        """SELECT scope, config_value FROM config
           WHERE config_key = 'stale_after_days'
             AND (scope = 'global' OR project_id = %s)
           ORDER BY scope""",
        (project_id,),
    )
    value: Any = None
    for row in rows:  # global first, project overwrites
        value = parse_json(row.get("config_value"))
    try:
        days = float(value) if value is not None else DEFAULT_STALE_AFTER_DAYS
    except (TypeError, ValueError):
        return DEFAULT_STALE_AFTER_DAYS
    return days if days >= 0 else DEFAULT_STALE_AFTER_DAYS


def park_task(
    engine: Engine, task_id: str, actor: str = "human", automatic: bool = False
) -> dict[str, Any]:
    """Park one task (manual board action, or the heartbeat marker).

    Refused for final statuses and while a claim is live — the same
    rules on both paths. Already parked is a no-op. The park write
    stamps the audit updated_* but never last_action_at.
    """
    use_actor(actor)
    task = _task(engine, task_id)
    if task["status"] == PARKED_STATUS:
        return task
    if task["status"] in FINAL_STATUSES:
        raise ValueError(
            f"task {task_id!r} is {task['status']!r} (final) — final "
            "statuses cannot go ON_STALE"
        )
    if task["status"] not in ELIGIBLE_STATUSES:
        raise ValueError(
            f"task {task_id!r} is {task['status']!r} — only "
            f"{'/'.join(ELIGIBLE_STATUSES)} can go ON_STALE"
        )
    claim = live_claim(engine, task_id)
    if claim is not None:
        raise ValueError(
            f"task {task_id!r} has a live claim (#{claim['claim_id']} by "
            f"{claim['worker_id']}) — release it or let it finish before parking"
        )
    with engine.transaction():
        moved = engine.execute(
            "UPDATE tasks SET status = 'ON_STALE' "
            "WHERE task_id = %s AND status IS NOT DISTINCT FROM %s",
            (task_id, task["status"]),
        )
        if moved == 0:
            raise ValueError(
                f"task {task_id!r} moved since this call read it — re-read and retry"
            )
        record_audit(
            engine, "task", task_id,
            "park:on_stale:auto" if automatic else "park:on_stale:manual",
            actor,
        )
    return _task(engine, task_id)


def resume_task(
    engine: Engine, task_id: str, actor: str = "human"
) -> dict[str, Any]:
    """Resume a parked task: status back to the phase-derived status.
    Resume is a board/human lifecycle action, not task action — it does
    NOT stamp last_action_at (idle clock keeps last real action; audit
    updated_at bumps and mark_stale_tasks graces on it). Non-parked:
    no-op (touch_task is the stamping path)."""
    use_actor(actor)
    task = _task(engine, task_id)
    if task["status"] != PARKED_STATUS:
        return task
    derived = phase_derived_status(engine, task)
    with engine.transaction():
        moved = engine.execute(
            "UPDATE tasks SET status = %s "
            "WHERE task_id = %s AND status = 'ON_STALE'",
            (derived, task_id),
        )
        if moved == 0:
            raise ValueError(
                f"task {task_id!r} moved since this call read it — re-read and retry"
            )
        record_audit(engine, "task", task_id, f"resume:{derived}", actor)
    return _task(engine, task_id)


def touch_task(engine: Engine, task_id: str, actor: str | None = None) -> None:
    """Record real action on a task: stamp last_action_at, and resume
    the task first if it is parked (human touch). Call inside the
    caller's transaction where there is one."""
    if actor:
        use_actor(actor)
    task = engine.fetchone(
        "SELECT status FROM tasks WHERE task_id = %s", (task_id,)
    )
    if task is None:
        return
    if task["status"] == PARKED_STATUS:
        resume_task(engine, task_id, actor or "human")
    engine.execute(
        "UPDATE tasks SET last_action_at = %s WHERE task_id = %s",
        (now_epoch(), task_id),
    )


def mark_stale_tasks(engine: Engine, now: int | None = None) -> list[str]:
    """The heartbeat marker: park every eligible task idle past its
    project's stale_after_days, with no live claim. Conditional UPDATE
    per task (status + last_action_at as read), so concurrent nodes
    marking the same task are idempotent — one wins, the rest no-op.
    Returns the task ids parked by this pass."""
    use_actor("system")
    now = now if now is not None else now_epoch()
    candidates = engine.fetchall(
        """SELECT task_id, project_id, status, last_action_at,
                  (SELECT MAX(created_at) FROM audit_trail
                   WHERE entity='task' AND entity_id=tasks.task_id
                     AND action LIKE 'resume:%%') AS resumed_at
           FROM tasks
           WHERE status = ANY(%s) AND last_action_at IS NOT NULL
           ORDER BY last_action_at""",
        (list(ELIGIBLE_STATUSES),),
    )
    thresholds: dict[str | None, float] = {}
    parked: list[str] = []
    for task in candidates:
        project_id = task.get("project_id")
        if project_id not in thresholds:
            thresholds[project_id] = stale_after_days(engine, project_id)
        # Grace: resumed task keeps old last_action_at; resume audit
        # time floors idle so it is not instantly re-parked.
        idle_seconds = now - max(int(task["last_action_at"]),
                                 int(task.get("resumed_at") or 0))
        if idle_seconds < thresholds[project_id] * 86400:
            continue
        if live_claim(engine, task["task_id"]) is not None:
            continue
        with engine.transaction():
            moved = engine.execute(
                "UPDATE tasks SET status = 'ON_STALE' "
                "WHERE task_id = %s AND status IS NOT DISTINCT FROM %s "
                "AND last_action_at IS NOT DISTINCT FROM %s",
                (task["task_id"], task["status"], task["last_action_at"]),
            )
            if moved:
                record_audit(engine, "task", task["task_id"],
                             "park:on_stale:auto", "system")
                parked.append(task["task_id"])
    return parked


# ---------------------------------------------------------------------------
# Dead-agent clear — the heartbeat reaper for agents rows.
#
# A registered agent with no fresh heartbeat or worklog within
# ladder.stale_after (config, minutes, default 30) and no live local
# harness process is dead: its session is gone and the row only
# misleads liveness reads (a stale plane still reads as registered, a
# stale worker still shows in status). The heartbeat loop deletes the
# row, audited, with a notice to the plane so the disappearance is a
# signal, not something discovered by re-reading state.
#
# All of these guards must hold before a row is cleared:
# - not the helper: the binding is human-owned (board/CLI pid bind)
#   and only the human unbinds it — a quiet helper is not a dead one;
# - node not paused: a paused node's agents are wound down on purpose
#   and expected to go stale; clearing them would erase the held/stale
#   picture the human is watching to judge a clean shutdown;
# - no holding claim (DECLARED / EXECUTING): the claim is live work
#   ownership — clearing its worker would orphan it. The claim must
#   be released/revoked/expired by its own path first, then the row
#   clears on a later pass;
# - its task is not WAITING_FOR_REVIEW: the seat is expected back for
#   the review arc (reviewer/author), so the row stays as the anchor
#   for that wait even while the heartbeat is stale.
# - no fresh worklog: worklog time is the second liveness signal, so a
#   worker still writing work is not cleared even if its heartbeat aged;
# - its local harness process is not alive: a waiting Codex session
#   (e.g. the plane while a worker executes a long task) does not call
#   MCP tools and its heartbeat ages out while the process is still
#   waiting. A live process is not dead; only rows whose process is
#   gone (or has no pid evidence) are cleared.
#
# An agent that never heartbeated (last_heartbeat NULL) is not cleared:
# there is no staleness evidence, and registration paths that bind
# without a heartbeat (helper-style) must not be reaped on a guess.
#
# Idempotent across nodes: the DELETE re-checks every guard plus the
# exact heartbeat read, so a heartbeat that lands between the scan and
# the delete (the agent was only asleep) saves the row, and when two
# nodes race the same dead row only the winner audits + notifies.
# ---------------------------------------------------------------------------

WAITING_FOR_REVIEW_STATUS = "WAITING_FOR_REVIEW"


def _dead_agent_guards(alias: str = "a") -> str:
    """The guard predicates shared by the scan and the conditional
    DELETE, so the two can never drift apart."""
    return f"""
        AND ({alias}.role IS NULL OR {alias}.role <> 'helper')
        AND NOT EXISTS (
            SELECT 1 FROM nodes n
            WHERE n.node_id = {alias}.node_id AND n.paused)
        AND NOT EXISTS (
            SELECT 1 FROM claims c
            WHERE c.worker_id = {alias}.agent_id
              AND c.status = ANY(%s))
        AND NOT EXISTS (
            SELECT 1 FROM tasks t
            WHERE t.task_id = {alias}.task_id
              AND t.status = %s)
        AND NOT EXISTS (
            SELECT 1 FROM worklog w
            WHERE w.agent_id = {alias}.agent_id
              AND w.created_at >= %s)
    """


def clear_dead_agents(
    engine: Engine, now: int | None = None, node_id: str | None = None
) -> list[str]:
    """Delete dead agents rows (see the guard list above).

    Returns the agent ids cleared by this pass. Each clear is one
    transaction: conditional DELETE + audit row + plane notice
    (notice_type ``agent_cleared``) — all three or none. node_id is the
    daemon's own node: process evidence inside agent_live is only
    consulted for rows on that node (a remote node's pid is not
    meaningful locally).
    """
    use_actor("system")
    now = now if now is not None else now_epoch()
    stale_after = _ladder_stale_after_minutes(engine)
    # The scan narrows to agents whose heartbeat is strictly beyond the
    # window; worklog freshness and live process evidence are checked by
    # the shared verdict before the conditional DELETE.
    threshold = now - stale_after * 60
    guard_params = [
        list(HOLDING_CLAIM_STATUSES), WAITING_FOR_REVIEW_STATUS, threshold,
    ]
    candidates = engine.fetchall(
        f"""SELECT a.agent_id, a.role, a.task_id, a.node_id, a.pid,
                   a.harness, a.last_heartbeat,
                   (SELECT MAX(w.created_at) FROM worklog w
                    WHERE w.agent_id = a.agent_id) AS last_worklog
            FROM agents a
            WHERE a.last_heartbeat IS NOT NULL
              AND a.last_heartbeat < %s
              {_dead_agent_guards()}
            ORDER BY a.last_heartbeat""",
        [threshold] + guard_params,
    )
    cleared: list[str] = []
    for agent in candidates:
        if agent_live(
            agent, now=now, stale_after=stale_after,
            worklog_at=agent.get("last_worklog"),
            local_node_id=node_id,
        ):
            continue  # live waiting session; its heartbeat merely aged out
        with engine.transaction():
            deleted = engine.execute(
                f"""DELETE FROM agents a
                    WHERE a.agent_id = %s
                      AND a.last_heartbeat IS NOT DISTINCT FROM %s
                      AND a.last_heartbeat < %s
                      {_dead_agent_guards()}""",
                [agent["agent_id"], agent["last_heartbeat"], threshold]
                + guard_params,
            )
            if not deleted:
                continue  # revived, guarded since the scan, or raced
            record_audit(engine, "agent", agent["agent_id"],
                         "clear:dead", "system")
            emit_notice(
                engine, agent.get("task_id"), "plane", "agent_cleared",
                {
                    "event": "agent_cleared",
                    "agent_id": agent["agent_id"],
                    "role": agent.get("role"),
                    "task_id": agent.get("task_id"),
                    "node_id": agent.get("node_id"),
                    "last_heartbeat": epoch_to_iso(agent["last_heartbeat"]),
                    "stale_after_minutes": stale_after,
                },
            )
            cleared.append(agent["agent_id"])
    return cleared
