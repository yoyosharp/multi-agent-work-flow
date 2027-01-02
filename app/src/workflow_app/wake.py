"""Wake decisions — the wake-gate hook's backstop (Phase 7, Layer 2 Q6).

The app decides whether a wake is needed at all, from DB state. The
wake-gate hook (Claude UserPromptSubmit) calls the wake-check CLI, which
answers from the DB instead of the v6 notice file.

A wake is needed when a judgment-requiring event is pending for that agent:
  - a pending notice for the role (and the task, for a worker), or
  - a pending inbox entry for the role (and the task) — HELD or
    RELEASED, i.e. not yet acked (CONSUMED never wakes), or
  - (worker) an EXECUTING claim on its task held by that worker (or any
    EXECUTING claim when the caller has no agent_id), or
  - a node-pause change for the agent's node: paused and the agent has
    not reported held (wind down now), or resumed while the agent's
    held report still stands (pick work back up). A held agent on a
    paused node is not woken for its claim — it already wound down.
There are no due dates in the schema, so "overdue" has no check here.

If the DB is unreachable the CLI allows the wake (the v6 rule-3 analogue:
the agent wakes and checks health / starts the watcher, instead of trusting
a stale answer). The agent itself fails closed on workflow reads.
"""

from __future__ import annotations

from typing import Any

from workflow_app.db import Engine, now_epoch
from workflow_app.guard import _resolve_task_id

# Stuck WAITING_FOR_REVIEW (2026-12-31 defect): task flipped to
# WAITING_FOR_REVIEW but a required artifact for its phase is still
# missing, so neither plane (waiting on human/verdict) nor worker
# (waiting on plane) acts — both idle, no wake. Aged past this
# threshold, the missing set is wake-worthy: plane owns routing a
# directive to the worker (or surfacing a human-owned item), worker
# owns producing what it can. Same threshold as the review reminder.
STUCK_WAITING_AFTER_SECONDS = 180

# ETA wake registration (2026-12-31 ruling): an agent submitting a
# parallel have-to-wait task registers its expected completion via
# heartbeat(eta_seconds=..., awaiting=<artifact/label>). At ETA+grace
# the tick nudges it if the awaited artifact still does not exist;
# a little-late completion is not a failure — nudges re-arm with
# backoff (grace, then +3m, +10m, +30m, hourly) and the agent extends
# the ETA by heartbeat while still running. A registered ETA also
# counts as liveness evidence (agent_live), so a long-running agent
# is not mistaken for a dead one.
ETA_GRACE_SECONDS = 60
ETA_BACKOFF_SECONDS = (60, 240, 840, 2640)  # cumulative past ETA
ETA_MAX_SECONDS = 4 * 3600


def eta_bucket(eta_at: Any, now: int | None = None) -> int:
    """0 = not due; else 1..len(backoff)+1, rising as backoff points
    pass. Bucket change is the re-nudge signal (signature component)."""
    if not eta_at:
        return 0
    overdue = (now_epoch() if now is None else now) - int(eta_at)
    if overdue < ETA_GRACE_SECONDS:
        return 0
    return sum(1 for point in ETA_BACKOFF_SECONDS if overdue >= point)


def eta_due(engine: Engine, agent: dict[str, Any],
            now: int | None = None) -> dict[str, Any] | None:
    """Due ETA for this agent row, or None. Clears itself (returns
    None) when the awaited artifact now exists on the agent's task."""
    eta_at = agent.get("wake_eta_at")
    bucket = eta_bucket(eta_at, now)
    if not bucket:
        return None
    awaiting = str(agent.get("wake_awaiting") or "").strip()
    task_id = agent.get("task_id")
    if awaiting and task_id:
        row = engine.fetchone(
            "SELECT COUNT(*) AS n FROM artifacts "
            "WHERE task_id = %s AND name = %s",
            (task_id, awaiting))
        if (row or {}).get("n"):
            return None  # awaited artifact arrived; no nudge
    return {"eta_at": int(eta_at), "awaiting": awaiting or None,
            "bucket": bucket,
            "overdue_seconds": (now_epoch() if now is None else now) - int(eta_at)}


def stuck_waiting_missing(
    engine: Engine,
    *,
    project_id: str | None = None,
    task_id: str | None = None,
    now: int | None = None,
) -> list[dict[str, Any]]:
    """WAITING_FOR_REVIEW tasks aged past the threshold whose current
    phase still misses required artifacts. Returns one dict per task:
    {task_id, phase, missing, updated_at}. Empty = nothing stuck."""
    from workflow_app.plane import _recorded_form, _required_artifacts_for_phase

    cutoff = (now_epoch() if now is None else now) - STUCK_WAITING_AFTER_SECONDS
    where = ["status = 'WAITING_FOR_REVIEW'",
             "COALESCE(updated_at, created_at, 0) <= %s"]
    params: list[Any] = [cutoff]
    if task_id:
        where.append("task_id = %s")
        params.append(task_id)
    if project_id:
        where.append("project_id = %s")
        params.append(project_id)
    rows = engine.fetchall(
        "SELECT task_id, project_id, form_id, form_version, phase, "
        "COALESCE(updated_at, created_at, 0) AS updated_at FROM tasks "
        f"WHERE {' AND '.join(where)} ORDER BY task_id",
        tuple(params),
    )
    stuck: list[dict[str, Any]] = []
    for task in rows:
        try:
            form = _recorded_form(engine, task)
        except ValueError:
            continue  # unrecorded form: not this check's defect to surface
        missing = _required_artifacts_for_phase(
            engine, task["task_id"], form, task["phase"])["missing"]
        if missing:
            stuck.append({
                "task_id": task["task_id"],
                "phase": task["phase"],
                "missing": missing,
                "updated_at": int(task["updated_at"] or 0),
            })
    return stuck


def wake_needed(engine: Engine, role: str, task_id: str | None = None,
                agent_id: str | None = None) -> dict[str, Any]:
    """Is a wake needed for this role (and task)? Returns the verdict + reasons."""
    reasons: list[str] = []
    # agent_shutdown notices are excluded from the notice counts below:
    # a successor record, not wake-worthy (2027-01-02 wake loop); the
    # row stays pending/readable via get_notices after resume.
    # Node pause: the change itself is wake-worthy, both ways. Needs
    # the agent row (its node + held report); without an agent_id the
    # pause check is skipped and the other reasons decide.
    held_on_paused_node = False
    if agent_id:
        agent = engine.fetchone(
            "SELECT node_id, held_at FROM agents WHERE agent_id = %s",
            (agent_id,))
        if agent is not None and agent.get("node_id"):
            from workflow_app.pause import is_node_paused

            paused = is_node_paused(engine, agent["node_id"])
            if paused and agent.get("held_at") is None:
                reasons.append(
                    f"node {agent['node_id']} is paused — finish the "
                    "current step, write handoff state, report held "
                    "with heartbeat(held=true)")
            elif paused:
                held_on_paused_node = True
            elif agent.get("held_at") is not None:
                reasons.append(
                    f"node {agent['node_id']} resumed — re-read state "
                    "and pick work back up")
    full_task_id = _resolve_task_id(engine, task_id) if task_id else None
    if full_task_id is not None:
        notices = engine.fetchone(
            """SELECT COUNT(*) AS n FROM notices
               WHERE recipient_role = %s AND is_pending AND task_id = %s
                 AND notice_type <> 'agent_shutdown'""",
            (role, full_task_id),
        )
        if (notices or {}).get("n"):
            reasons.append(f"{notices['n']} pending notice(s) for task {full_task_id}")
        inbox = engine.fetchone(
            """SELECT COUNT(*) AS n FROM inbox
               WHERE recipient_role = %s AND status IN ('HELD', 'RELEASED') AND task_id = %s""",
            (role, full_task_id),
        )
        if (inbox or {}).get("n"):
            reasons.append(f"{inbox['n']} pending inbox entr(ies) for task {full_task_id}")
        if role == "worker" and not held_on_paused_node:
            if agent_id:
                claim = engine.fetchone(
                    """SELECT COUNT(*) AS n FROM claims
                       WHERE task_id = %s AND worker_id = %s
                         AND status = 'EXECUTING'""",
                    (full_task_id, agent_id),
                )
            else:
                claim = engine.fetchone(
                    """SELECT COUNT(*) AS n FROM claims
                       WHERE task_id = %s AND status = 'EXECUTING'""",
                    (full_task_id,),
                )
            if (claim or {}).get("n"):
                reasons.append(f"EXECUTING claim on task {full_task_id}")
    else:
        notices = engine.fetchone(
            """SELECT COUNT(*) AS n FROM notices
               WHERE recipient_role = %s AND is_pending
                 AND notice_type <> 'agent_shutdown'""",
            (role,),
        )
        if (notices or {}).get("n"):
            reasons.append(f"{notices['n']} pending notice(s) for role {role}")
        inbox = engine.fetchone(
            """SELECT COUNT(*) AS n FROM inbox
               WHERE recipient_role = %s AND status IN ('HELD', 'RELEASED')""",
            (role,),
        )
        if (inbox or {}).get("n"):
            reasons.append(f"{inbox['n']} pending inbox entr(ies) for role {role}")
    # Plane parity with codex_wake: an unrecorded review slot aged past
    # the reminder threshold is wake-worthy (the review-subagent may
    # have finished while the plane was idle; record_review clears it).
    if role == "plane" and not held_on_paused_node:
        from workflow_app.codex_wake import REVIEW_REMINDER_AFTER_SECONDS

        cutoff = now_epoch() - REVIEW_REMINDER_AFTER_SECONDS
        if full_task_id is not None:
            row = engine.fetchone(
                """SELECT COUNT(*) AS n FROM reviews
                   WHERE task_id = %s AND verdict IS NULL
                     AND created_at <= %s""",
                (full_task_id, cutoff),
            )
        else:
            row = engine.fetchone(
                """SELECT COUNT(*) AS n FROM reviews r
                   JOIN tasks t ON t.task_id = r.task_id
                   WHERE r.verdict IS NULL AND r.created_at <= %s
                     AND t.status NOT IN ('DONE', 'DELIVERED', 'CANCEL')""",
                (cutoff,),
            )
        if (row or {}).get("n"):
            reasons.append(
                f"{row['n']} unrecorded review slot(s) awaiting "
                "record_review (review-subagent may have finished)")
    # ETA wake point passed (+grace/backoff) and awaited artifact
    # still missing: nudge the waiter to check/extend/escalate.
    if agent_id and not held_on_paused_node:
        agent = engine.fetchone(
            "SELECT agent_id, task_id, wake_eta_at, wake_awaiting "
            "FROM agents WHERE agent_id = %s", (agent_id,))
        due = eta_due(engine, agent) if agent else None
        if due:
            reasons.append(
                f"ETA wake point passed ({due['overdue_seconds']}s "
                f"overdue, backoff step {due['bucket']}) awaiting "
                f"{due['awaiting'] or 'parallel result'} — check for "
                "the result; still running => extend via "
                "heartbeat(eta_seconds=...), done => act on it, "
                "stuck => surface/escalate")
    # Stuck WAITING_FOR_REVIEW + missing required artifact: plane owns
    # routing/surfacing, worker owns producing what it can — neither
    # may idle waiting on the other.
    if role in ("plane", "worker") and not held_on_paused_node:
        if role == "worker" and full_task_id is None:
            stuck = []
        else:
            stuck = stuck_waiting_missing(engine, task_id=full_task_id)
        for item in stuck:
            owner = ("route a directive to the live worker naming it "
                     "(human-owned: surface to human)"
                     if role == "plane" else
                     "submit it if you can produce it, else send_inbox "
                     "naming the human/plane-owned item")
            reasons.append(
                f"task {item['task_id']} WAITING_FOR_REVIEW at "
                f"{item['phase']} missing required artifact(s): "
                f"{', '.join(item['missing'])} — {owner}")
    return {"needed": bool(reasons), "reasons": reasons}
