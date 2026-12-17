"""Wake decisions — the wake-gate hook's backstop (Phase 7, Layer 2 Q6).

The app decides whether a wake is needed at all, from DB state. The
wake-gate hook (Claude UserPromptSubmit) calls the wake-check CLI, which
answers from the DB instead of the v6 notice file.

A wake is needed when a judgment-requiring event is pending for that agent:
  - a pending notice for the role (and the task, for a worker), or
  - a pending inbox entry for the role (and the task) — HELD or
    RELEASED, i.e. not yet acked (CONSUMED never wakes), or
  - (worker) an EXECUTING claim on its task (there is work to do).
There are no due dates in the schema, so "overdue" has no check here.

If the DB is unreachable the CLI allows the wake (the v6 rule-3 analogue:
the agent wakes and checks health / starts the watcher, instead of trusting
a stale answer). The agent itself fails closed on workflow reads.
"""

from __future__ import annotations

from typing import Any

from workflow_app.db import Engine
from workflow_app.guard import _resolve_task_id


def wake_needed(engine: Engine, role: str, task_id: str | None = None) -> dict[str, Any]:
    """Is a wake needed for this role (and task)? Returns the verdict + reasons."""
    reasons: list[str] = []
    full_task_id = _resolve_task_id(engine, task_id) if task_id else None
    if full_task_id is not None:
        notices = engine.fetchone(
            """SELECT COUNT(*) AS n FROM notices
               WHERE recipient_role = %s AND is_pending AND task_id = %s""",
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
        if role == "worker":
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
               WHERE recipient_role = %s AND is_pending""",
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
    return {"needed": bool(reasons), "reasons": reasons}
