"""Read tools — compact, queryable reads (replaces full-file reads).

Design (Layer 3 Q6, compact-read contract): read tools take an id cursor
(after_id, primary for the agent's incremental reads) and a time filter
(since); time is just metadata on the row, not the mechanism. Read tools
return parameterized slices, not fixed tails.

Limit and status-filter parameters were open in the design (Layer 3 Q6); the
use case table decides them in practice — use case 1 requires the task list
filtered by status or form, and a slice needs a bound, so list_tasks takes
status / form_id / project_id filters and a limit parameter (default 50,
clamped to 1..200). That is an implementation choice inside the decided
contract (parameterized slices), not a design change.

JSON: rows carry timestamps; datetimes are converted to ISO strings so the
tool results are JSON-serializable.
"""

from __future__ import annotations

from typing import Any

from workflow_app.db import Engine, iso_to_epoch, parse_json, parse_json_fields, serialise_row

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def _clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, limit))


def _serialise(row: dict[str, Any]) -> dict[str, Any]:
    """Make a DB row JSON-serializable (datetimes / epoch ints -> ISO strings)."""
    return serialise_row(row) or {}


def _parse_since(since: str | None) -> int | None:
    """An ISO timestamp as epoch seconds (design §3.1), or None.

    A naive timestamp is read as UTC — the same rule the app uses for
    every stored timestamp.
    """
    if since is None:
        return None
    try:
        return iso_to_epoch(since)
    except ValueError:
        raise ValueError(f"since must be an ISO timestamp, got {since!r}") from None


def list_tasks(
    engine: Engine,
    status: str | None = None,
    form_id: str | None = None,
    project_id: str | None = None,
    after_id: str | None = None,
    since: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """List tasks, filtered by status / form / project, cursor-paginated.

    Ordered by task_id (slugs are date-prefixed, so this is chronological in
    practice). after_id is the last task_id seen. Only the matching tasks,
    with status and phase, are returned.
    """
    where = ["1 = 1"]
    params: list[Any] = []
    if status is not None:
        where.append("status = %s")
        params.append(status)
    if form_id is not None:
        where.append("form_id = %s")
        params.append(form_id)
    if project_id is not None:
        where.append("project_id = %s")
        params.append(project_id)
    if after_id is not None:
        where.append("task_id > %s")
        params.append(after_id)
    since_epoch = _parse_since(since)
    if since_epoch is not None:
        where.append("created_at >= %s")
        params.append(since_epoch)
    params.append(_clamp_limit(limit))
    rows = engine.fetchall(
        f"""SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                   created_at, updated_at
            FROM tasks WHERE {' AND '.join(where)}
            ORDER BY task_id LIMIT %s""",
        params,
    )
    return [_serialise(row) for row in rows]


def get_task(engine: Engine, task_id: str) -> dict[str, Any]:
    """One task's full story: task, form and version, phase, claim, gate verdicts."""
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                  created_at, updated_at
           FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r}")
    form = engine.fetchone(
        """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                  charter_requirements, done_criteria, carve_outs
           FROM forms WHERE form_id = %s AND form_version = %s""",
        (task["form_id"], task["form_version"]),
    )
    if form is not None:
        # The form's JSON columns are stored as TEXT (design §3.1).
        form = parse_json_fields(
            form, "phases", "gates", "artifacts", "charter_requirements",
            "done_criteria", "carve_outs",
        )
    claim = engine.fetchone(
        """SELECT claim_id, worker_id, phase, resource_tokens, status, reason, created_at
           FROM claims WHERE task_id = %s ORDER BY claim_id DESC LIMIT 1""",
        (task_id,),
    )
    if claim is not None:
        claim = {**claim, "resource_tokens": parse_json(claim.get("resource_tokens"))}
    decisions = engine.fetchall(
        """SELECT decision_id, gate, verdict, decided_by, expires_at, created_at
           FROM decisions WHERE task_id = %s ORDER BY decision_id""",
        (task_id,),
    )
    return {
        "task": _serialise(task),
        "form": _serialise(form) if form is not None else None,
        "claim": _serialise(claim) if claim is not None else None,
        "decisions": [_serialise(row) for row in decisions],
    }


def get_notices(
    engine: Engine,
    recipient_role: str | None = None,
    after_id: int | None = None,
    since: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Pending-only notices, cursor-paginated. Reading does not consume them."""
    where = ["is_pending"]
    params: list[Any] = []
    if recipient_role is not None:
        where.append("recipient_role = %s")
        params.append(recipient_role)
    if after_id is not None:
        where.append("notice_id > %s")
        params.append(after_id)
    since_epoch = _parse_since(since)
    if since_epoch is not None:
        where.append("created_at >= %s")
        params.append(since_epoch)
    params.append(_clamp_limit(limit))
    rows = engine.fetchall(
        f"""SELECT notice_id, task_id, recipient_role, notice_type, body, is_pending,
                   created_at
            FROM notices WHERE {' AND '.join(where)}
            ORDER BY notice_id LIMIT %s""",
        params,
    )
    return [
        _serialise({**row, "body": parse_json(row.get("body"))}) for row in rows
    ]


def get_inbox(
    engine: Engine,
    recipient_role: str | None = None,
    after_id: int | None = None,
    since: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Inbox rows, cursor-paginated. Status is HELD / RELEASED / CONSUMED."""
    where = ["1 = 1"]
    params: list[Any] = []
    if recipient_role is not None:
        where.append("recipient_role = %s")
        params.append(recipient_role)
    if after_id is not None:
        where.append("inbox_id > %s")
        params.append(after_id)
    since_epoch = _parse_since(since)
    if since_epoch is not None:
        where.append("created_at >= %s")
        params.append(since_epoch)
    params.append(_clamp_limit(limit))
    rows = engine.fetchall(
        f"""SELECT inbox_id, task_id, sender, recipient_role, message_type, body,
                   status, created_at
            FROM inbox WHERE {' AND '.join(where)}
            ORDER BY inbox_id LIMIT %s""",
        params,
    )
    return [
        _serialise({**row, "body": parse_json(row.get("body"))}) for row in rows
    ]


def list_forms(engine: Engine) -> list[dict[str, Any]]:
    """One summary row per (form_id, form_version): id, versions, phase/gate names."""
    rows = engine.fetchall(
        """SELECT form_id, form_version, schema_version, phases, gates
           FROM forms ORDER BY form_id, form_version"""
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        phases = parse_json(row.get("phases")) or []
        gates = parse_json(row.get("gates")) or []
        out.append(
            {
                "form_id": row["form_id"],
                "form_version": row["form_version"],
                "schema_version": row["schema_version"],
                "phases": [entry.get("phase") for entry in phases],
                "gates": [gate.get("gate") for gate in gates],
            }
        )
    return out


def get_form(engine: Engine, form_id: str, form_version: int | None = None) -> dict[str, Any]:
    """The full form row. form_version None = the registry's latest version."""
    if form_version is None:
        row = engine.fetchone(
            """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                      charter_requirements, done_criteria, carve_outs
               FROM forms WHERE form_id = %s ORDER BY form_version DESC LIMIT 1""",
            (form_id,),
        )
    else:
        row = engine.fetchone(
            """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                      charter_requirements, done_criteria, carve_outs
               FROM forms WHERE form_id = %s AND form_version = %s""",
            (form_id, form_version),
        )
    if row is None:
        raise ValueError(f"no such form: {form_id!r} (version {form_version})")
    return _serialise(parse_json_fields(
        row, "phases", "gates", "artifacts", "charter_requirements",
        "done_criteria", "carve_outs",
    ))
