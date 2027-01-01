"""Project notes — standing project guidance for every agent in a project.

Stored as the recognized ``project_notes`` config key, project scope
only (``scope='project'``, ``project_id=<project>``). The plane records
durable guidance through the existing ``load_config`` tool; writes
APPEND (exact repeats deduped) instead of replacing prior notes, so a
new instruction never silently erases an older one. The canonical
stored value is a JSON list of strings; a legacy plain-string value
(the shape the first live row was written in) reads as a one-note list.

Delivery: ``declare_role``'s boot_state carries the notes for the
agent's declared project (plane: declared project; worker: declared
task's project), and task assembled instructions render them as a
prominent project-guidance section. Role-only assembly has no project
context, so boot_state is the delivery path there.
"""

from __future__ import annotations

from typing import Any

from workflow_app.db import Engine, parse_json

PROJECT_NOTES_KEY = "project_notes"

# Total guidance delivered at every boot in the project: cap it so the
# standing-guidance channel cannot grow into a per-boot token tax.
# Writes beyond the cap are refused clearly, never truncated silently.
MAX_PROJECT_NOTES_CHARS = 4000


def normalize_project_notes(value: Any) -> list[str]:
    """Canonical note list from a stored/written value.

    Accepts a plain string (legacy row / single-note write) or a list
    of strings. Notes are stripped, empties dropped, exact repeats
    deduped preserving order. Anything else is a refusal — a malformed
    guidance value must surface, not be silently coerced.
    """
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, list):
        items = value
    else:
        raise ValueError(
            "project_notes value must be a note string or a list of note "
            f"strings, got {type(value).__name__} — example: "
            "load_config(project_id='<project>', "
            "config_key='project_notes', config_value='<note>')"
        )
    notes: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError(
                "project_notes entries must be strings, got "
                f"{type(item).__name__}: {item!r}"
            )
        note = item.strip()
        if note and note not in notes:
            notes.append(note)
    return notes


def project_notes_chars(notes: list[str]) -> int:
    """Total guidance size the cap measures (notes + separators)."""
    return sum(len(note) for note in notes) + max(0, len(notes) - 1)


def fetch_project_notes(engine: Engine, project_id: str | None) -> list[str]:
    """The project's standing guidance notes ([] when none/unknown).

    Project scope only: a global ``project_notes`` row is not guidance
    for any project and is never delivered. A malformed stored value
    reads as no notes rather than breaking boot/assembly — the write
    path refuses malformed values, so this only covers hand-edited rows.
    """
    if not project_id:
        return []
    try:
        row = engine.fetchone(
            """SELECT config_value FROM config
               WHERE scope = 'project' AND project_id = %s
               AND config_key = %s""",
            (project_id, PROJECT_NOTES_KEY),
        )
    except Exception:  # noqa: BLE001 — pre-config DB: no guidance yet
        return []
    if row is None:
        return []
    try:
        return normalize_project_notes(parse_json(row.get("config_value")))
    except ValueError:
        return []
