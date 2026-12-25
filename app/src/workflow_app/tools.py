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

import json
from typing import Any

from workflow_app.db import Engine, iso_to_epoch, parse_json, parse_json_fields, serialise_row
from workflow_app.roles import TASK_SCOPED_ROLES, caller_project_id, caller_scope

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

# List-view body preview cap (fix round 4, day report §3b.1): a paginated
# inbox/notices walk must not ship full bodies — limit counts rows, not
# bytes, and consumed decision bodies ran ~0.8 KB/row. List rows carry a
# preview + truncation flag + full byte size; the full body is one detail
# fetch away (get_inbox(inbox_id=...) / get_notices(notice_id=...)).
BODY_PREVIEW_CHARS = 200

INBOX_STATUSES = ("HELD", "RELEASED", "CONSUMED")
# Pending = not yet acked. The get_inbox default, mirroring get_notices'
# is_pending: catch-up reads see what needs action, not history.
INBOX_PENDING_STATUSES = ("HELD", "RELEASED")


def _clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, limit))


def _serialise(row: dict[str, Any]) -> dict[str, Any]:
    """Make a DB row JSON-serializable (datetimes / epoch ints -> ISO strings)."""
    return serialise_row(row) or {}


def _body_fields(raw_body: Any, *, detail: bool = False) -> dict[str, Any]:
    """Body fields for a list/detail row: preview, truncation flag, size.

    ``body`` is the full parsed body when it fits the preview cap (or on a
    detail fetch); when truncated it is None and ``body_preview`` carries
    the first BODY_PREVIEW_CHARS of the serialised body — fetch the row by
    id for the full body. ``body_bytes`` is the stored body's byte size.
    """
    if raw_body is None:
        return {"body": None, "body_preview": "", "body_truncated": False,
                "body_bytes": 0}
    parsed = parse_json(raw_body)
    stored = raw_body if isinstance(raw_body, str) else json.dumps(parsed)
    serialised = json.dumps(parsed) if parsed is not None else stored
    truncated = not detail and len(serialised) > BODY_PREVIEW_CHARS
    return {
        "body": None if truncated else parsed,
        "body_preview": serialised[:BODY_PREVIEW_CHARS],
        "body_truncated": truncated,
        "body_bytes": len(stored.encode("utf-8")),
    }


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
        raise ValueError(f"since must be an ISO timestamp, got {since!r}; example: since='2026-12-21T09:00:00+07:00'") from None


def _cross_project_refusal(what: str, declared: str) -> ValueError:
    """The named cross-project refusal (never a silent empty/no-such):
    agents retry from the message, they do not reverse-engineer."""
    return ValueError(
        f"cross-project read refused: {what} belongs to another project; "
        f"your declared project is {declared!r} and reads are scoped to it "
        "— do not retry around this; example: "
        "list_tasks(agent_id='<your agent_id>', status='IN_PROGRESS')"
    )


def _check_task_project(
    engine: Engine, declared: str | None, task_id: str | None, what: str
) -> None:
    """Refuse a single-row read whose task is outside the declared project.

    Project-less rows (task_id IS NULL) stay visible (ruling point B);
    unscoped callers (declared None) are unchanged (ruling point A).
    """
    if declared is None or task_id is None:
        return
    row = engine.fetchone(
        "SELECT project_id FROM tasks WHERE task_id = %s", (task_id,)
    )
    if row is not None and row["project_id"] != declared:
        raise _cross_project_refusal(what, declared)


def _project_scope_clause(declared: str | None) -> tuple[str, list[Any]]:
    """WHERE fragment scoping a task_id-carrying table to the declared
    project, keeping task_id IS NULL rows visible. Unscoped: no clause."""
    if declared is None:
        return "1 = 1", []
    return (
        "(task_id IS NULL OR task_id IN "
        "(SELECT task_id FROM tasks WHERE project_id = %s))",
        [declared],
    )


def _read_scope_clause(engine: Engine, agent_id: str | None) -> tuple[str, list[Any], dict[str, Any]]:
    """WHERE fragment for notices/inbox reads by caller role.

    Worker/reviewer: own declared task + NULL-task global rows only.
    Plane: declared-project scope (unchanged). Helper: exempt (no
    narrowing). Unregistered: plane bootstrap, unscoped (unchanged).
    """
    scope = caller_scope(engine, agent_id)
    if scope["role"] in TASK_SCOPED_ROLES:
        if scope["task_id"]:
            return "(task_id IS NULL OR task_id = %s)", [scope["task_id"]], scope
        return "task_id IS NULL", [], scope
    where, params = _project_scope_clause(scope["project_id"])
    return where, params, scope


def _check_task_scope(scope: dict[str, Any], task_id: str | None, what: str) -> None:
    """Refuse a single-row read outside a worker/reviewer own task."""
    if scope["role"] in TASK_SCOPED_ROLES and task_id is not None \
            and task_id != scope["task_id"]:
        raise ValueError(
            f"cross-task read refused: {what} belongs to task {task_id!r}; "
            f"your declared task is {scope['task_id']!r} and {scope['role']} "
            "reads are scoped to it plus global (task-less) rows — do not "
            "retry around this"
        )


def list_tasks(
    engine: Engine,
    status: str | None = None,
    form_id: str | None = None,
    project_id: str | None = None,
    after_id: str | None = None,
    since: str | None = None,
    limit: int | None = None,
    agent_id: str | None = None,
) -> list[dict[str, Any]]:
    """List tasks, filtered by status / form / project, cursor-paginated.

    Ordered by task_id (slugs are date-prefixed, so this is chronological in
    practice). after_id is the last task_id seen. Only the matching tasks,
    with status and phase, are returned.

    Project scoping: when agent_id names a caller with a declared project,
    the list is forced to that project; an explicit different project_id
    is refused as a cross-project read. Undeclared callers are unscoped.
    """
    declared = caller_project_id(engine, agent_id)
    if declared is not None:
        if project_id is not None and project_id != declared:
            raise _cross_project_refusal(f"project {project_id!r}", declared)
        project_id = declared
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


def get_task(
    engine: Engine, task_id: str, agent_id: str | None = None
) -> dict[str, Any]:
    """One task's full story: task, form and version, phase, claim, gate verdicts.

    A caller with a declared project reading another project's task is
    refused by name (cross-project), never silently as no-such-task.
    """
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                  created_at, updated_at
           FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r} — task_id is the slug from list_tasks, e.g. get_task(task_id='2026-12-21-example-task')")
    declared = caller_project_id(engine, agent_id)
    if declared is not None and task["project_id"] != declared:
        raise _cross_project_refusal(f"task {task_id!r}", declared)
    form = engine.fetchone(
        """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                  charter_requirements, done_criteria, carve_outs, slot_policy
           FROM forms WHERE form_id = %s AND form_version = %s""",
        (task["form_id"], task["form_version"]),
    )
    if form is not None:
        # The form's JSON columns are stored as TEXT (design §3.1).
        form = parse_json_fields(
            form, "phases", "gates", "artifacts", "charter_requirements",
            "done_criteria", "carve_outs", "slot_policy",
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


def get_artifact(
    engine: Engine,
    task_id: str,
    name: str,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """One artifact's full body, by latest version (RC4).

    The evidence-read route that adjudication requires: verdicts must be
    grounded in artifact BODIES, and until this tool the only read path
    was raw psql on artifacts.content_ref (unaudited, unprovenanced).
    Cross-project reads are refused by name, like get_task.
    """
    task = engine.fetchone(
        "SELECT task_id, project_id FROM tasks WHERE task_id = %s",
        (task_id,),
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r} — task_id is the slug from list_tasks, e.g. get_artifact(task_id='2026-12-21-example-task', name='manual-test-evidence.md')")
    declared = caller_project_id(engine, agent_id)
    if declared is not None and task["project_id"] != declared:
        raise _cross_project_refusal(f"task {task_id!r} artifacts", declared)
    row = engine.fetchone(
        """SELECT artifact_id, task_id, name, phase, kind, required,
                  content_ref, created_at
           FROM artifacts WHERE task_id = %s AND name = %s
           ORDER BY artifact_id DESC LIMIT 1""",
        (task_id, name),
    )
    if row is None:
        raise ValueError(
            f"no artifact {name!r} on task {task_id!r} — the evidence read "
            "refused is exactly the failure this guards against: a verdict must trace "
            "to a real artifact body. Submit it first (submit_artifact), or "
            "check the name against the form's artifacts[]"
        )
    return {
        "artifact": _serialise(row),
        "content": row["content_ref"],
        "bytes": len((row["content_ref"] or "").encode("utf-8", "replace")),
    }


def get_notices(
    engine: Engine,
    recipient_role: str | None = None,
    after_id: int | None = None,
    since: str | None = None,
    limit: int | None = None,
    notice_id: int | None = None,
    agent_id: str | None = None,
) -> list[dict[str, Any]]:
    """Pending-only notices, cursor-paginated. Reading does not consume them.

    List bodies are previews (body_preview / body_truncated / body_bytes);
    pass notice_id for the single-row detail fetch with the full body.
    A caller with a declared project sees only its project's notices plus
    project-less (task_id IS NULL) rows; a cross-project detail fetch is
    refused by name.
    """
    declared = caller_project_id(engine, agent_id)
    scope_where, scope_params, scope = _read_scope_clause(engine, agent_id)
    if notice_id is not None:
        row = engine.fetchone(
            """SELECT notice_id, task_id, recipient_role, notice_type, body,
                      is_pending, created_at
               FROM notices WHERE notice_id = %s""",
            (notice_id,),
        )
        if row is None:
            raise ValueError(f"no such notice: {notice_id} — notice_id is the integer id from get_notices, e.g. get_notices(notice_id=42)")
        _check_task_project(engine, declared, row.get("task_id"),
                            f"notice {notice_id}")
        _check_task_scope(scope, row.get("task_id"), f"notice {notice_id}")
        return [_serialise({**row, **_body_fields(row.get("body"), detail=True)})]
    where = ["is_pending", scope_where]
    params: list[Any] = list(scope_params)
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
        _serialise({**row, **_body_fields(row.get("body"))}) for row in rows
    ]


def _inbox_status_filter(status: str | None) -> tuple[str, list[Any]]:
    """The status WHERE fragment for get_inbox.

    Default (None or "PENDING") is pending only — HELD + RELEASED, the
    not-yet-acked set, mirroring get_notices' is_pending. History is
    opt-in: one status (HELD / RELEASED / CONSUMED) or ALL.
    """
    if status is None or status == "PENDING":
        return "status = ANY(%s)", [list(INBOX_PENDING_STATUSES)]
    if status == "ALL":
        return "1 = 1", []
    if status in INBOX_STATUSES:
        return "status = %s", [status]
    raise ValueError(
        f"unknown inbox status {status!r} (expected one of PENDING, "
        f"{', '.join(INBOX_STATUSES)}, ALL; default PENDING = HELD + RELEASED)"
    )


def get_inbox(
    engine: Engine,
    recipient_role: str | None = None,
    after_id: int | None = None,
    since: str | None = None,
    limit: int | None = None,
    status: str | None = None,
    inbox_id: int | None = None,
    agent_id: str | None = None,
) -> list[dict[str, Any]]:
    """Inbox rows, cursor-paginated, pending by default.

    Default status filter is PENDING (HELD + RELEASED — not yet acked);
    CONSUMED history is opt-in via status="CONSUMED" or status="ALL".
    Ack what you acted on (ack_decision) so it leaves the pending set.
    List bodies are previews (body_preview / body_truncated / body_bytes);
    pass inbox_id for the single-row detail fetch with the full body.
    A caller with a declared project sees only its project's rows plus
    project-less (task_id IS NULL) rows; a cross-project detail fetch is
    refused by name.
    """
    declared = caller_project_id(engine, agent_id)
    scope_where, scope_params, scope = _read_scope_clause(engine, agent_id)
    status_where, status_params = _inbox_status_filter(status)
    if inbox_id is not None:
        row = engine.fetchone(
            """SELECT inbox_id, task_id, sender, recipient_role, message_type,
                      body, status, created_at
               FROM inbox WHERE inbox_id = %s""",
            (inbox_id,),
        )
        if row is None:
            raise ValueError(f"no such inbox entry: {inbox_id} — inbox_id is the integer id from get_inbox, e.g. get_inbox(inbox_id=42)")
        _check_task_project(engine, declared, row.get("task_id"),
                            f"inbox entry {inbox_id}")
        _check_task_scope(scope, row.get("task_id"), f"inbox entry {inbox_id}")
        return [_serialise({**row, **_body_fields(row.get("body"), detail=True)})]
    where = [status_where, scope_where]
    params: list[Any] = list(status_params) + list(scope_params)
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
        _serialise({**row, **_body_fields(row.get("body"))}) for row in rows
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
                      charter_requirements, done_criteria, carve_outs, slot_policy
               FROM forms WHERE form_id = %s ORDER BY form_version DESC LIMIT 1""",
            (form_id,),
        )
    else:
        row = engine.fetchone(
            """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                      charter_requirements, done_criteria, carve_outs, slot_policy
               FROM forms WHERE form_id = %s AND form_version = %s""",
            (form_id, form_version),
        )
    if row is None:
        raise ValueError(f"no such form: {form_id!r} (version {form_version}) — form_id is one of list_forms(), e.g. get_form(form_id='feature')")
    return _serialise(parse_json_fields(
        row, "phases", "gates", "artifacts", "charter_requirements",
        "done_criteria", "carve_outs", "slot_policy",
    ))
