"""Qn/Dn/Fn decisiveness protocol (v7.0.5, form migration v0 -> v1).

Agents resolve what they can; only the residue prompts the human; every
self-resolution is recorded for review-by-exception. The slot policy is
per-form data (forms.slot_policy, declared in the v1 seed forms): which
slot types are agent-resolvable first, what evidence a self-resolution
must carry, and which triggers force human fill.

Enforcement direction: the mechanical check sits on the agent surfacing
action, never on the human fill. An agent escalating a slot the form
declares agent-resolvable first is refused unless the escalation record
shows worker attempt + plane attempt both failed (or a declared human
trigger applies). The human filling any slot, prompted or not, is never
refused — board slot submits record a human resolution row and always
succeed.

Records: slot_attempts (structured escalation attempt rows) and
slot_resolutions (resolved_by / evidence / confidence, the ledger the
board shows). Tasks recorded against form v0 carry no slot policy and
are grandfathered: no check, exactly as granted tasks keep their form.

A-slot shape (2026-12-23, reviewer role): every Qn/Dn/Fn slot carries
author + filled_by. The reviewer authors Fn slots (record_review
findings, stamped author=<reviewer>); Qn author is the asker, Dn
author the proposer/escalator. The author never fills its own slot —
an agent resolve_slot outcome='resolved' on a slot it authored is
refused by name. The human override fills any slot anytime (board
slot submit / fill_decision), stamped filled_by='human' and audited;
enforcement never sits on the human fill.
"""

from __future__ import annotations

import json
from typing import Any

from workflow_app.audit import record_audit
from workflow_app.db import Engine, now_epoch, parse_json, serialise_row, use_actor
from workflow_app.roles import require_role
from workflow_app.stale import require_not_parked, touch_task

SLOT_TYPES = ("Q", "D", "F")
CONFIDENCE_LEVELS = ("low", "medium", "high")
OUTCOMES = ("resolved", "failed", "escalate")


def slot_policy(engine: Engine, task: dict[str, Any]) -> dict[str, Any]:
    """The task's recorded form slot policy ({} for v0 tasks)."""
    row = engine.fetchone(
        """SELECT slot_policy FROM forms
           WHERE form_id = %s AND form_version = %s""",
        (task["form_id"], task["form_version"]),
    )
    if row is None:
        return {}
    policy = parse_json(row.get("slot_policy"))
    return policy if isinstance(policy, dict) else {}


def _failed_attempt_roles(
    engine: Engine, task_id: str, slot_type: str, slot_ref: str
) -> set[str]:
    rows = engine.fetchall(
        """SELECT DISTINCT attempted_by FROM slot_attempts
           WHERE task_id = %s AND slot_type = %s AND slot_ref = %s
             AND outcome = 'failed'""",
        (task_id, slot_type, slot_ref),
    )
    return {row["attempted_by"] for row in rows}


def check_escalation(
    engine: Engine,
    task: dict[str, Any],
    slot_type: str,
    slot_ref: str,
    human_trigger: str | None = None,
) -> None:
    """Refuse an agent surfacing a human prompt without the record.

    No policy (form v0) or a slot type the form does not declare
    agent-resolvable first: always allowed. A declared human trigger
    (human-only information, irreversible/high-risk Dn, contested or
    criterion-waiving Fn, tied-Qn Dn) always surfaces. Otherwise the
    worker + plane failed attempts must both be on record.
    """
    policy = slot_policy(engine, task).get(slot_type) or {}
    if not policy.get("agent_resolvable_first"):
        return
    triggers = policy.get("human_triggers") or []
    if human_trigger and human_trigger in triggers:
        return
    required = policy.get("attempts_required") or ["worker", "plane"]
    failed = _failed_attempt_roles(engine, task["task_id"], slot_type, slot_ref)
    missing = [role for role in required if role not in failed]
    if missing:
        raise ValueError(
            f"decisiveness: slot {slot_type}{slot_ref} on task "
            f"{task['task_id']!r} is agent-resolvable first (form "
            f"{task['form_id']} v{task['form_version']}); surfacing it to "
            f"the human needs failed attempts from {', '.join(required)} "
            f"on record — missing: {', '.join(missing)}. Attempt the "
            "resolution first (resolve_slot outcome='failed' with what "
            "you checked), or declare a human trigger "
            f"({', '.join(triggers) or 'none declared'})."
        )


def record_resolution(
    engine: Engine,
    task_id: str,
    slot_type: str,
    slot_ref: str,
    summary: str,
    resolution: str | None,
    resolved_by: str,
    evidence: str | None,
    confidence: str | None,
    status: str,
    author: str | None = None,
    filled_by: str | None = None,
) -> dict[str, Any]:
    row = engine.fetchone(
        """INSERT INTO slot_resolutions
               (task_id, slot_type, slot_ref, summary, resolution,
                resolved_by, evidence, confidence, status, author,
                filled_by, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING resolution_id, task_id, slot_type, slot_ref, summary,
                     resolution, resolved_by, evidence, confidence, status,
                     author, filled_by, created_at""",
        (task_id, slot_type, slot_ref, summary, resolution, resolved_by,
         evidence, confidence, status, author, filled_by, now_epoch()),
    )
    assert row is not None
    return serialise_row(row) or {}


def slot_author(
    engine: Engine, task_id: str, slot_type: str, slot_ref: str
) -> str | None:
    """The recorded author of an A-slot, or None when unrecorded.

    Earliest author wins: slot_attempts / slot_resolutions author
    stamps, and for Fn the finding's author inside reviews.findings
    (the reviewer who recorded it). Legacy rows carry NULL author —
    no author, no author-fill refusal (grandfathered).
    """
    for table, order in (("slot_attempts", "attempt_id"),
                         ("slot_resolutions", "resolution_id")):
        row = engine.fetchone(
            f"""SELECT author FROM {table}
                WHERE task_id = %s AND slot_type = %s AND slot_ref = %s
                  AND author IS NOT NULL ORDER BY {order} LIMIT 1""",
            (task_id, slot_type, slot_ref),
        )
        if row is not None and row.get("author"):
            return str(row["author"])
    if slot_type == "F":
        ref = slot_ref if slot_ref.startswith("F") else f"F{slot_ref}"
        for row in engine.fetchall(
            "SELECT findings FROM reviews WHERE task_id = %s ORDER BY review_id",
            (task_id,),
        ):
            for index, finding in enumerate(parse_json(row.get("findings")) or []):
                if not isinstance(finding, dict):
                    continue
                finding_ref = str(finding.get("finding") or f"F{index}")
                if finding_ref in (ref, slot_ref) and finding.get("author"):
                    return str(finding["author"])
    return None


def resolve_slot(
    engine: Engine,
    task_id: str,
    slot_type: str,
    slot_ref: str,
    outcome: str,
    summary: str,
    resolution: str | None = None,
    evidence: str | None = None,
    confidence: str | None = None,
    human_trigger: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Record a slot attempt / self-resolution / escalation
    (worker+plane; reviewer authors/escalates Fn only).

    outcome='failed': this role attempted and could not resolve — the
    structured attempt row the escalation check reads.
    outcome='resolved': self-resolved; evidence is required when the
    form policy says so; the ledger row is status 'adopted'.
    outcome='escalate': surface to the human — refused unless worker +
    plane failed attempts are on record or a declared human trigger
    applies. Creates the ledger row (status 'escalated') and a RELEASED
    inbox entry to the plane naming the slot.
    """
    use_actor(agent_id or "plane")
    role = require_role(engine, agent_id, "worker", "plane", "reviewer")
    if slot_type not in SLOT_TYPES:
        raise ValueError(f"slot_type must be one of {SLOT_TYPES}, got {slot_type!r}")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
    if not (slot_ref or "").strip():
        raise ValueError("resolve_slot needs a slot_ref (e.g. '3' for Q3)")
    if not (summary or "").strip():
        raise ValueError("resolve_slot needs a summary")
    if confidence is not None and confidence not in CONFIDENCE_LEVELS:
        raise ValueError(
            f"confidence must be one of {CONFIDENCE_LEVELS}, got {confidence!r}"
        )
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase
           FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r}")
    require_not_parked(task)
    if role == "reviewer" and slot_type != "F":
        raise ValueError(
            "a reviewer authors Fn slots only — Qn/Dn slots belong to "
            "the worker/plane seats; ask via ask_qa or record findings "
            "with record_review"
        )
    if role == "reviewer" and outcome == "resolved":
        raise ValueError(
            "a reviewer never fills an Fn slot — Fn fill belongs to "
            "the worker/plane/human seats (the author never fills its "
            "own slot); escalate it or leave it for adjudication"
        )
    author = slot_author(engine, task_id, slot_type, slot_ref)
    if outcome == "resolved" and author and agent_id and author == agent_id:
        raise ValueError(
            f"author conflict: {agent_id!r} authored slot "
            f"{slot_type}{slot_ref} on task {task_id!r} and may not fill "
            "it — another seat (worker/plane) or the human fills it; "
            "the human override is always allowed"
        )
    policy = slot_policy(engine, task).get(slot_type) or {}
    if outcome == "resolved":
        if not (resolution or "").strip():
            raise ValueError("a resolved slot needs the resolution text")
        if policy.get("evidence_required") and not (evidence or "").strip():
            raise ValueError(
                f"form {task['form_id']} v{task['form_version']} requires "
                f"evidence for a self-resolved {slot_type} slot"
            )
    if outcome == "escalate":
        check_escalation(engine, task, slot_type, slot_ref, human_trigger)
    with engine.transaction():
        attempt = engine.fetchone(
            """INSERT INTO slot_attempts
                   (task_id, slot_type, slot_ref, attempted_by, outcome,
                    summary, evidence, confidence, author, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING attempt_id""",
            (task_id, slot_type, slot_ref, role,
             "failed" if outcome == "failed" else outcome,
             summary, evidence, confidence,
             author or (agent_id if outcome != 'resolved' else None),
             now_epoch()),
        )
        result: dict[str, Any] = {
            "attempt_id": attempt["attempt_id"] if attempt else None,
            "task_id": task_id, "slot_type": slot_type,
            "slot_ref": slot_ref, "outcome": outcome, "attempted_by": role,
            "author": author or (agent_id if outcome != "resolved" else None),
            "filled_by": (agent_id or role) if outcome == "resolved" else None,
        }
        if outcome in ("resolved", "escalate"):
            ledger = record_resolution(
                engine, task_id, slot_type, slot_ref, summary,
                resolution if outcome == "resolved" else None,
                role, evidence, confidence,
                "adopted" if outcome == "resolved" else "escalated",
                author=author or (agent_id if outcome == 'escalate' else None),
                filled_by=(agent_id or role) if outcome == "resolved" else None,
            )
            result["resolution"] = ledger
        if outcome == "escalate":
            engine.execute(
                """INSERT INTO inbox (task_id, sender, recipient_role,
                                      message_type, body, status, created_at)
                   VALUES (%s, %s, 'plane', 'slot_escalation', %s,
                           'RELEASED', %s)""",
                (task_id, agent_id or role,
                 json.dumps({"slot_type": slot_type, "slot_ref": slot_ref,
                             "summary": summary,
                             "human_trigger": human_trigger}),
                 now_epoch()),
            )
        touch_task(engine, task_id, agent_id or role)
        record_audit(engine, "task", task_id,
                     f"slot:{slot_type}{slot_ref}:{outcome}",
                     agent_id or role)
    return result


def ledger_rows(
    engine: Engine,
    task_id: str | None = None,
    resolved_by: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Decisiveness ledger rows, newest first, filterable by task/resolver."""
    clauses, params = [], []
    if task_id:
        clauses.append("task_id = %s")
        params.append(task_id)
    if resolved_by:
        clauses.append("resolved_by = %s")
        params.append(resolved_by)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = engine.fetchall(
        f"""SELECT resolution_id, task_id, slot_type, slot_ref, summary,
                   resolution, resolved_by, evidence, confidence, status,
                   author, filled_by, created_at
            FROM slot_resolutions {where}
            ORDER BY resolution_id DESC LIMIT %s""",
        params + [limit],
    )
    return [serialise_row(row) or {} for row in rows]
