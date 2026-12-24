"""Pending area — the pre-task inbox (migration 0039, pending_items).

Work that is not a task yet lands here first: a finding, a request, a
note from any seat. Nothing in the pending area is claimable or
scheduled; it waits for one decision:

- promote: create the intake task (the form's first phase — ``intake``
  on the feature form) with the item's provenance stamped into the
  goal, and record the new task id on the item;
- hold: park the item (state HELD) — still open, still listed, just
  marked as deliberately waiting;
- dismiss: close it without a task;
- duplicate: close it as a duplicate of another pending item
  (``duplicate_of`` names the surviving item).

States: PENDING / HELD are open; PROMOTED / DISMISSED / DUPLICATE are
terminal. Repeating the decision that already closed (or held) an
item is a no-op returning the item — a double Submit never creates a
second task. A different decision on a terminal item is refused by
name.

Every write is audited (audit_trail, entity ``pending_item``) in the
same transaction as the change. The audit columns on the row itself
(created_at/created_by/updated_at/updated_by) are set explicitly
here, so the module is correct whether or not ``pending_items`` has
been added to db.AUDIT_MUTATING_TABLES yet.
"""

from __future__ import annotations

from typing import Any, Iterable

from workflow_app.audit import record_audit
from workflow_app.db import Engine, now_epoch, serialise_row, use_actor

OPEN_STATES = ("PENDING", "HELD")
TERMINAL_STATES = ("PROMOTED", "DISMISSED", "DUPLICATE")
STATES = OPEN_STATES + TERMINAL_STATES

# Decision verb -> the state it lands the item in.
DECISIONS = {
    "promote": "PROMOTED",
    "dismiss": "DISMISSED",
    "hold": "HELD",
    "duplicate": "DUPLICATE",
}
_DECISION_ALIASES = {
    "promoted": "promote",
    "dismissed": "dismiss",
    "held": "hold",
    "duplicate_of": "duplicate",
}

_COLUMNS = (
    "pending_id, source, author, body, state, duplicate_of, "
    "promoted_task_id, project_id, created_at, created_by, "
    "updated_at, updated_by"
)


def _row(engine: Engine, pending_id: int) -> dict[str, Any]:
    row = engine.fetchone(
        f"SELECT {_COLUMNS} FROM pending_items WHERE pending_id = %s",
        (pending_id,),
    )
    if row is None:
        raise ValueError(f"no such pending item: {pending_id!r}")
    return row


def get_pending(engine: Engine, pending_id: int) -> dict[str, Any]:
    """One pending item by id (epoch stamps serialised to ISO)."""
    return serialise_row(_row(engine, int(pending_id))) or {}


def add_pending(
    engine: Engine,
    body: str,
    *,
    source: str = "board",
    author: str | None = None,
    project_id: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Add one item to the pending area (state PENDING). Audited.

    ``source`` is where it came from (board / plane / worker / a tool
    name); ``author`` is who raised it (defaults to ``actor``, then
    ``source``). ``project_id``, when given, must be a registered
    project — it is the project a later promote creates the task in
    unless the decision overrides it.
    """
    if not body or not str(body).strip():
        raise ValueError(
            "add_pending needs a non-empty body — example: "
            "add_pending(body='<what needs doing>', source='plane', "
            "project_id='<project>')"
        )
    actor = actor or author or source
    author = author or actor
    use_actor(actor)
    if project_id is not None:
        project = engine.fetchone(
            "SELECT 1 AS ok FROM projects WHERE project_id = %s",
            (project_id,),
        )
        if project is None:
            raise ValueError(f"no such project: {project_id!r}")
    now = now_epoch()
    with engine.transaction():
        row = engine.fetchone(
            """INSERT INTO pending_items
                   (source, author, body, state, duplicate_of,
                    promoted_task_id, project_id,
                    created_at, created_by, updated_at, updated_by)
               VALUES (%s, %s, %s, 'PENDING', NULL, NULL, %s,
                       %s, %s, %s, %s)
               RETURNING pending_id""",
            (source, author, str(body), project_id, now, actor, now, actor),
        )
        assert row is not None  # RETURNING on the insert above
        record_audit(engine, "pending_item", str(row["pending_id"]),
                     "add", actor)
        return get_pending(engine, int(row["pending_id"]))


def list_pending(
    engine: Engine,
    *,
    state: str | Iterable[str] | None = None,
    project_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Pending items, oldest first (inbox order).

    Default: the open items (PENDING + HELD). ``state`` narrows to one
    state (or an iterable of states); ``state="ALL"`` lists everything
    including terminal items. ``project_id`` narrows to one project.
    """
    if state is None:
        states: list[str] | None = list(OPEN_STATES)
    elif isinstance(state, str):
        states = None if state.upper() == "ALL" else [state.upper()]
    else:
        states = [str(s).upper() for s in state]
    if states is not None:
        unknown = [s for s in states if s not in STATES]
        if unknown:
            raise ValueError(
                f"unknown pending state(s) {unknown!r} — one of "
                f"{'/'.join(STATES)} or ALL"
            )
    clauses: list[str] = []
    params: list[Any] = []
    if states is not None:
        clauses.append("state = ANY(%s)")
        params.append(states)
    if project_id is not None:
        clauses.append("project_id = %s")
        params.append(project_id)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    rows = engine.fetchall(
        f"SELECT {_COLUMNS} FROM pending_items {where}"
        "ORDER BY pending_id ASC LIMIT %s",
        params + [limit or 100],
    )
    return [serialise_row(row) or {} for row in rows]


def _provenance_goal(item: dict[str, Any], actor: str) -> str:
    """The promoted task's goal: the item body, provenance stamped in.

    The stamp is the trace back from the intake task to the pending
    item that spawned it (id, source, author, project, promoter).
    """
    return (
        f"{item['body']}\n\n"
        "---\n"
        f"Promoted from pending item #{item['pending_id']} "
        f"(source: {item.get('source') or 'unknown'}, "
        f"author: {item.get('author') or 'unknown'}, "
        f"project: {item.get('project_id') or 'unknown'}, "
        f"promoted by: {actor})."
    )


def decide_pending(
    engine: Engine,
    pending_id: int,
    decision: str,
    *,
    actor: str = "human",
    duplicate_of: int | None = None,
    form_id: str = "feature",
    project_id: str | None = None,
    task_id: str | None = None,
    goal: str | None = None,
) -> dict[str, Any]:
    """Decide one pending item. Audited; returns the item.

    ``decision`` is promote / dismiss / hold / duplicate
    (``duplicate_of`` also accepted as the verb). Promote creates the
    intake task via plane.create_task — so the actor must pass the
    plane check (a declared plane, or the human/board default) — in
    ``project_id`` or the item's own project, under ``form_id``
    (default feature, the form whose first phase is intake), with
    ``goal`` defaulting to the body + provenance stamp. The created
    task rides back on the result as ``task``; its id is recorded as
    ``promoted_task_id``. Duplicate needs ``duplicate_of`` naming
    another existing item.

    Idempotent on repeat: deciding an item into the state it already
    holds returns it unchanged (no second task, no second audit row).
    A different decision on a terminal item is refused.
    """
    verb = str(decision or "").strip().lower()
    verb = _DECISION_ALIASES.get(verb, verb)
    if verb not in DECISIONS:
        raise ValueError(
            f"unknown pending decision {decision!r} — one of "
            "promote/dismiss/hold/duplicate, e.g. "
            "decide_pending(pending_id=1, decision='promote')"
        )
    target_state = DECISIONS[verb]
    pending_id = int(pending_id)
    use_actor(actor)
    item = _row(engine, pending_id)

    # Repeat of the decision that already landed: no-op.
    if item["state"] == target_state:
        if verb != "duplicate" or duplicate_of is None or (
            int(duplicate_of) == item.get("duplicate_of")
        ):
            return serialise_row(item) or {}
    if item["state"] in TERMINAL_STATES:
        raise ValueError(
            f"pending item #{pending_id} is already {item['state']} "
            "(terminal) — it cannot be decided again"
        )

    task: dict[str, Any] | None = None
    with engine.transaction():
        if verb == "promote":
            # Lazy import: plane is the task-creation authority (form,
            # project, scope checks); pending never re-implements it.
            from workflow_app.plane import _generate_task_id, create_task

            promote_project = project_id or item.get("project_id")
            if not promote_project:
                raise ValueError(
                    f"pending item #{pending_id} has no project — "
                    "promote needs project_id (the project the intake "
                    "task is created in)"
                )
            task = create_task(
                engine, form_id, goal or _provenance_goal(item, actor),
                promote_project,
                # Slug from the body alone — the provenance stamp in
                # the goal must not leak into the task id.
                task_id=task_id or _generate_task_id(engine, item["body"]),
                agent_id=actor,
            )
            # create_task set the audit actor to the caller; restore
            # ours for the pending write below.
            use_actor(actor)
        elif verb == "duplicate":
            if duplicate_of is None:
                raise ValueError(
                    "duplicate decision needs duplicate_of=<pending_id> "
                    "naming the surviving item"
                )
            if int(duplicate_of) == pending_id:
                raise ValueError(
                    f"pending item #{pending_id} cannot be a duplicate "
                    "of itself"
                )
            _row(engine, int(duplicate_of))  # must exist

        moved = engine.execute(
            """UPDATE pending_items
               SET state = %s, duplicate_of = %s, promoted_task_id = %s,
                   project_id = COALESCE(%s, project_id),
                   updated_at = %s, updated_by = %s
               WHERE pending_id = %s AND state = ANY(%s)""",
            (
                target_state,
                int(duplicate_of) if verb == "duplicate" else item.get("duplicate_of"),
                task["task_id"] if task else item.get("promoted_task_id"),
                project_id if verb == "promote" else None,
                now_epoch(), actor,
                pending_id, list(OPEN_STATES),
            ),
        )
        if moved == 0:
            # Lost a race: another seat decided it first. The whole
            # transaction (including a just-created task) rolls back.
            current = _row(engine, pending_id)
            raise ValueError(
                f"pending item #{pending_id} moved to "
                f"{current['state']} since this call read it — "
                "re-read and retry"
            )
        record_audit(engine, "pending_item", str(pending_id),
                     f"decide:{verb}", actor)
        result = get_pending(engine, pending_id)
    if task is not None:
        result["task"] = serialise_row(task) or task
    return result


# Short aliases matching the add/decide vocabulary of the area. (No
# `list` alias: it would shadow the builtin inside this module.)
add = add_pending
decide = decide_pending

__all__ = [
    "OPEN_STATES", "TERMINAL_STATES", "STATES", "DECISIONS",
    "add_pending", "list_pending", "decide_pending", "get_pending",
    "add", "decide",
]
