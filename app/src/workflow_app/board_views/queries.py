"""Shared read helpers for the board view-models.

All SQL assembly and legacy schema-degradation rules live here so the
screen builders stay declarative and the SSR layer only renders DTOs.
"""

from __future__ import annotations

import json
from typing import Any

from workflow_app.board_views.dto import (
    ART_CONSUMED,
    ART_FILLED,
    ART_FRESH,
    ART_TO_FILL,
    IMPLICIT_AREA_TYPE,
    ArtifactView,
    ClaimView,
    DecisionView,
    MigrationWarning,
    ReviewView,
    SlotView,
)
from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.errors import is_db_connection_error
from workflow_app.db import (
    Engine,
    epoch_to_iso,
    iso_to_epoch,
    now_epoch,
    parse_json_fields,
)


def to_epoch(value: Any) -> int | None:
    """Normalise an epoch/ISO/None timestamp to epoch seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            parsed = iso_to_epoch(value)
            return parsed
    return None


def to_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return epoch_to_iso(value)


def stale_after_minutes(engine: Engine, caller: CallerContext) -> int:
    require_human(caller)
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' "
        "AND config_key = %s",
        ("ladder.stale_after",),
    )
    try:
        return int(row["config_value"]) if row is not None else 30
    except (TypeError, ValueError):
        return 30


def living_workers(engine: Engine, caller: CallerContext) -> list[dict[str, Any]]:
    """Workers with a live heartbeat (within ladder.stale_after)."""
    require_human(caller)
    stale_after = stale_after_minutes(engine, caller)
    threshold = now_epoch() - stale_after * 60
    return engine.fetchall(
        """SELECT agent_id, task_id, last_heartbeat FROM agents
           WHERE role = 'worker' AND last_heartbeat IS NOT NULL
           AND last_heartbeat > %s
           ORDER BY last_heartbeat DESC""",
        (threshold,),
    )


def artifact_slot_state(
    index: int,
    current: int,
    phase: str,
    name: str,
    artifacts: list[dict[str, Any]],
) -> tuple[str, dict[str, Any] | None]:
    """State of one required artifact slot in one phase occurrence."""
    same = [
        row
        for row in artifacts
        if row["name"] == name and row.get("phase") == phase
    ]
    if same:
        row = same[-1]
        if index == current:
            return ART_FRESH, row
        if index < current:
            return ART_CONSUMED, row
        return ART_FILLED, row
    carried = [row for row in artifacts if row["name"] == name]
    if carried:
        return ART_FILLED, carried[-1]
    return ART_TO_FILL, None


def _optional_query(
    engine: Engine,
    primary_sql: str,
    primary_params: tuple[Any, ...],
    fallback_sql: str,
    fallback_params: tuple[Any, ...],
) -> list[dict[str, Any]]:
    try:
        return engine.fetchall(primary_sql, primary_params)
    except Exception as exc:  # noqa: BLE001 — optional-column degrade only
        if is_db_connection_error(exc):
            raise
        return engine.fetchall(fallback_sql, fallback_params)


def load_form_definition(
    engine: Engine, caller: CallerContext, form_id: str, form_version: Any
) -> dict[str, Any]:
    """Recorded form's phases/gates; absent form -> empty structure."""
    require_human(caller)
    form = engine.fetchone(
        "SELECT phases, gates FROM forms WHERE form_id = %s AND form_version = %s",
        (form_id, form_version),
    )
    if form is None:
        return {"found": False, "phases": [], "gates": [], "raw": None}
    parsed = parse_json_fields(form, "phases", "gates") or {}
    phases = parsed.get("phases") or []
    gates = parsed.get("gates") or []
    return {
        "found": True,
        "phases": list(phases),
        "gates": list(gates),
        "raw": parsed,
    }


def phase_names_for(
    engine: Engine, caller: CallerContext, form_id: str, form_version: Any
) -> list[str]:
    require_human(caller)
    return [
        str(entry.get("phase") or "")
        for entry in load_form_definition(
            engine, caller, form_id, form_version
        )["phases"]
    ]


def entry_for_phase(
    entries: list[dict[str, Any]], phase: str | None
) -> dict[str, Any] | None:
    for entry in entries:
        if entry.get("phase") == phase:
            return entry
    return None


def step_id_for_phase(
    entries: list[dict[str, Any]],
    phase: str | None,
    task: dict[str, Any] | None = None,
) -> str | None:
    entry = entry_for_phase(entries, phase)
    if entry is not None:
        step_id = entry.get("step_id")
        if step_id:
            return str(step_id)
    if task is not None and task.get("step_id"):
        return str(task.get("step_id"))
    return phase


def load_task_row(
    engine: Engine, caller: CallerContext, task_id: str
) -> dict[str, Any] | None:
    """Task row with the optional step_id column read safely."""
    require_human(caller)
    try:
        return engine.fetchone(
            """SELECT t.task_id, t.project_id, t.form_id, t.form_version,
                      t.status, t.phase, t.goal, t.created_at, t.updated_at,
                      t.last_action_at, to_jsonb(t) ->> 'step_id' AS step_id
               FROM tasks t WHERE t.task_id = %s""",
            (task_id,),
        )
    except Exception as exc:  # noqa: BLE001 — pre-0039 has no step_id
        if is_db_connection_error(exc):
            raise
        return engine.fetchone(
            """SELECT task_id, project_id, form_id, form_version, status,
                      phase, goal, created_at, updated_at, last_action_at
               FROM tasks WHERE task_id = %s""",
            (task_id,),
        )


def migration_warnings(
    engine: Engine, caller: CallerContext
) -> list[MigrationWarning]:
    """Incomplete tasks whose recorded form version trails the latest."""
    require_human(caller)
    rows = engine.fetchall(
        """SELECT t.task_id, t.form_id, t.form_version, f.latest
           FROM tasks t
           JOIN (SELECT form_id, MAX(form_version) AS latest FROM forms
                 GROUP BY form_id) f ON f.form_id = t.form_id
           WHERE t.status NOT IN ('DONE', 'DELIVERED', 'CANCEL')
           AND t.form_version < f.latest"""
    )
    out: list[MigrationWarning] = []
    for row in rows:
        message = (
            f"{row['task_id']} (form {row['form_id']} v{row['form_version']}, "
            f"latest v{row['latest']})"
        )
        out.append(
            MigrationWarning(
                kind="form_migration",
                task_id=str(row["task_id"]),
                form_id=str(row["form_id"]),
                form_version=row.get("form_version"),
                latest=row.get("latest"),
                message=message,
            )
        )
    return out


def load_claims(
    engine: Engine, caller: CallerContext, task_id: str
) -> list[ClaimView]:
    require_human(caller)
    rows = engine.fetchall(
        """SELECT claim_id, worker_id, phase, status, reason, created_at
           FROM claims WHERE task_id = %s ORDER BY claim_id""",
        (task_id,),
    )
    return [ClaimView(**row) for row in rows]


def load_decisions(
    engine: Engine, caller: CallerContext, task_id: str
) -> list[DecisionView]:
    require_human(caller)
    rows = _optional_query(
        engine,
        """SELECT d.decision_id, d.gate, d.verdict, d.decided_by, d.status,
                  d.expires_at, d.created_at,
                  to_jsonb(d) ->> 'phase' AS phase,
                  to_jsonb(d) ->> 'author' AS author,
                  to_jsonb(d) ->> 'filled_by' AS filled_by
           FROM decisions d WHERE d.task_id = %s ORDER BY d.decision_id""",
        (task_id,),
        """SELECT decision_id, gate, verdict, decided_by, status, expires_at,
                  created_at FROM decisions
           WHERE task_id = %s ORDER BY decision_id""",
        (task_id,),
    )
    return [DecisionView(**row) for row in rows]


def load_reviews(
    engine: Engine, caller: CallerContext, task_id: str
) -> list[ReviewView]:
    require_human(caller)
    rows = _optional_query(
        engine,
        """SELECT r.review_id, r.phase, r.reviewer, r.verdict, r.findings,
                  r.updated_at, r.created_at,
                  to_jsonb(r) ->> 'step_id' AS step_id
           FROM reviews r WHERE r.task_id = %s ORDER BY r.review_id""",
        (task_id,),
        """SELECT review_id, phase, reviewer, verdict, findings, updated_at,
                  created_at FROM reviews
           WHERE task_id = %s ORDER BY review_id""",
        (task_id,),
    )
    out: list[ReviewView] = []
    for row in rows:
        parsed = parse_json_fields(row, "findings").get("findings") or []
        out.append(
            ReviewView(
                review_id=int(row["review_id"]),
                phase=row.get("phase"),
                reviewer=row.get("reviewer"),
                verdict=row.get("verdict"),
                findings=list(parsed) if isinstance(parsed, list) else [],
                updated_at=row.get("updated_at"),
                created_at=row.get("created_at"),
                step_id=row.get("step_id"),
            )
        )
    return out


def load_artifacts(
    engine: Engine, caller: CallerContext, task_id: str, *, with_size: bool = False
) -> list[ArtifactView]:
    require_human(caller)
    if with_size:
        rows = engine.fetchall(
            """SELECT artifact_id, name, phase, kind, content_ref,
                      created_at, updated_at,
                      length(COALESCE(content_ref,'')) AS size_chars
               FROM artifacts WHERE task_id = %s ORDER BY artifact_id""",
            (task_id,),
        )
    else:
        rows = engine.fetchall(
            """SELECT artifact_id, name, phase, kind, content_ref,
                      created_at, updated_at
               FROM artifacts WHERE task_id = %s ORDER BY artifact_id""",
            (task_id,),
        )
    return [
        ArtifactView(
            artifact_id=int(row["artifact_id"]),
            name=str(row.get("name") or ""),
            phase=row.get("phase"),
            kind=row.get("kind"),
            content_ref=row.get("content_ref"),
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
            size_chars=row.get("size_chars"),
        )
        for row in rows
    ]


def _attempt_rows(engine: Engine, task_id: str) -> list[dict[str, Any]]:
    try:
        return engine.fetchall(
            "SELECT slot_type, slot_ref FROM slot_attempts WHERE task_id = %s",
            (task_id,),
        )
    except Exception as exc:  # noqa: BLE001 — pre-0022 has no ledger
        if is_db_connection_error(exc):
            raise
        return []


def _row_to_dict(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return value


def build_slots(
    engine: Engine,
    caller: CallerContext,
    task: dict[str, Any],
    *,
    entries: list[dict[str, Any]] | None = None,
) -> list[SlotView]:
    """Unified Qn/Fn/Dn slot views, last-updated first, stable labels."""
    require_human(caller)
    task_id = task["task_id"]
    if entries is None:
        if task.get("form_id") is not None and task.get("form_version") is not None:
            entries = load_form_definition(
                engine, caller, task["form_id"], task["form_version"]
            )["phases"]
        else:
            entries = []
    attempt_rows = _attempt_rows(engine, task_id)
    attempt_map: dict[tuple[str, str], int] = {}
    for row in attempt_rows:
        slot_type = str(row.get("slot_type") or "").upper()
        slot_ref = str(row.get("slot_ref") or "")
        key = (slot_type, slot_ref)
        attempt_map[key] = attempt_map.get(key, 0) + 1

    area_id = f"{task.get('project_id') or ''}:{IMPLICIT_AREA_TYPE}"
    slots: list[SlotView] = []

    questions = _optional_query(
        engine,
        """SELECT q.qa_id, q.question, q.answer, q.status, q.updated_at,
                  to_jsonb(q) ->> 'phase' AS phase,
                  to_jsonb(q) ->> 'author' AS author,
                  to_jsonb(q) ->> 'filled_by' AS filled_by
           FROM qa q WHERE q.task_id = %s ORDER BY q.qa_id""",
        (task_id,),
        """SELECT qa_id, question, answer, status, updated_at
           FROM qa WHERE task_id = %s ORDER BY qa_id""",
        (task_id,),
    )
    for index, row in enumerate(questions, 1):
        legacy_ref = str(row["qa_id"])
        slot_ref = f"Q{index}"
        candidates = {legacy_ref, slot_ref}
        attempts = sum(
            attempt_map.get(("Q", ref), 0) for ref in candidates
        )
        slots.append(
            SlotView(
                slot_type="Q",
                slot_ref=slot_ref,
                slot_id=int(row["qa_id"]),
                label=f"Q{index}",
                phase=row.get("phase"),
                step_id=step_id_for_phase(entries, row.get("phase"), task),
                status=row.get("status"),
                value=str(row.get("answer") or ""),
                prompt=str(row.get("question") or ""),
                updated_at=row.get("updated_at"),
                author=row.get("author"),
                filled_by=row.get("filled_by"),
                attempts=attempts,
                form_field=f"qa_{row['qa_id']}",
                legacy_ref=legacy_ref,
                area_id=area_id,
                area_type=IMPLICIT_AREA_TYPE,
            )
        )

    reviews = engine.fetchall(
        "SELECT review_id, phase, findings, updated_at FROM reviews "
        "WHERE task_id = %s ORDER BY review_id",
        (task_id,),
    )
    for row in reviews:
        findings = parse_json_fields(row, "findings").get("findings") or []
        for index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            raw_ref = str(finding.get("finding") or index)
            label = raw_ref if raw_ref.startswith("F") else f"F{raw_ref}"
            legacy_ref = f"{row['review_id']}_{index}"
            candidates = {
                legacy_ref,
                raw_ref,
                label,
                str(index),
                f"F{index}",
            }
            attempts = sum(
                attempt_map.get(("F", ref), 0) for ref in candidates
            )
            slots.append(
                SlotView(
                    slot_type="F",
                    slot_ref=label,
                    slot_id=int(row["review_id"]),
                    label=label,
                    phase=row.get("phase"),
                    step_id=step_id_for_phase(entries, row.get("phase"), task),
                    status="REVIEW",
                    value=str(finding.get("verdict") or ""),
                    prompt=str(finding.get("text") or ""),
                    updated_at=row.get("updated_at"),
                    author=(
                        str(finding["author"])
                        if finding.get("author") is not None
                        else None
                    ),
                    filled_by=(
                        str(finding["filled_by"])
                        if finding.get("filled_by") is not None
                        else None
                    ),
                    attempts=attempts,
                    form_field=f"fn_{row['review_id']}_{index}",
                    legacy_ref=legacy_ref,
                    finding_ref=raw_ref,
                    finding_index=index,
                    review_id=int(row["review_id"]),
                    review_label=int(row["review_id"]),
                    area_id=area_id,
                    area_type=IMPLICIT_AREA_TYPE,
                )
            )

    decisions = _optional_query(
        engine,
        """SELECT d.decision_id, d.gate, d.verdict, d.status, d.updated_at,
                  to_jsonb(d) ->> 'phase' AS phase,
                  to_jsonb(d) ->> 'author' AS author,
                  to_jsonb(d) ->> 'filled_by' AS filled_by
           FROM decisions d WHERE d.task_id = %s ORDER BY d.decision_id""",
        (task_id,),
        """SELECT decision_id, gate, verdict, status, updated_at
           FROM decisions WHERE task_id = %s ORDER BY decision_id""",
        (task_id,),
    )
    for index, row in enumerate(decisions, 1):
        legacy_ref = str(row["decision_id"])
        slot_ref = f"D{index}"
        candidates = {legacy_ref, slot_ref}
        attempts = sum(
            attempt_map.get(("D", ref), 0) for ref in candidates
        )
        slots.append(
            SlotView(
                slot_type="D",
                slot_ref=slot_ref,
                slot_id=int(row["decision_id"]),
                label=f"D{index}",
                phase=row.get("phase"),
                step_id=step_id_for_phase(entries, row.get("phase"), task),
                status=row.get("status"),
                value=str(row.get("verdict") or ""),
                prompt=f"gate {row.get('gate') or ''}",
                updated_at=row.get("updated_at"),
                author=row.get("author"),
                filled_by=row.get("filled_by"),
                attempts=attempts,
                form_field=f"dn_{row['decision_id']}",
                legacy_ref=legacy_ref,
                gate=row.get("gate"),
                area_id=area_id,
                area_type=IMPLICIT_AREA_TYPE,
            )
        )

    slots.sort(
        key=lambda slot: int(to_epoch(slot.updated_at) or 0),
        reverse=True,
    )
    return slots


def parse_form_value(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


__all__ = [
    "artifact_slot_state",
    "build_slots",
    "entry_for_phase",
    "living_workers",
    "load_artifacts",
    "load_claims",
    "load_decisions",
    "load_form_definition",
    "load_reviews",
    "load_task_row",
    "migration_warnings",
    "parse_form_value",
    "phase_names_for",
    "stale_after_minutes",
    "step_id_for_phase",
    "to_epoch",
    "to_iso",
]
