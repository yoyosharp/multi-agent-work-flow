"""Board form-management preview + readable goal (2026-12-26)."""

from __future__ import annotations

import json
from pathlib import Path

from workflow_app.board import (
    _form_edit_preview_html, _forms_html, _goal_summary_html,
    _migration_export_sql, _page, _sequence_diagram_svg,
    _validate_edited_form,
)

SEEDS = Path(__file__).resolve().parents[1] / "seeds" / "forms.json"
ROLES = Path(__file__).resolve().parents[1] / "seeds" / "agent_roles.json"


class _FakeEngine:
    """Serves the seed forms as DB rows (JSON text, like Postgres)."""

    def __init__(self) -> None:
        self.forms = json.loads(SEEDS.read_text())["forms"]
        self.roles = {r["name"]: r["template"]
                      for r in json.loads(ROLES.read_text())["agent_roles"]}

    def fetchall(self, sql, _params=None):
        if "FROM transitions" in sql:
            return [{"from_status": "PLANNED", "to_status": "IN_PROGRESS",
                     "gate": None}]
        if "FROM config" in sql:
            return [{"config_key": "ladder.hot", "scope": "global",
                     "project_id": None, "config_value": "3"}]
        return [{"form_id": f["form_id"], "form_version": f["form_version"]}
                for f in self.forms]

    def fetchone(self, sql, params):
        if "FROM agent_roles" in sql:
            return {"template": self.roles[params[0]]}
        form = next(f for f in self.forms
                    if f["form_id"] == params[0]
                    and f["form_version"] == params[1])
        row = dict(form)
        for key in ("phases", "gates", "artifacts", "charter_requirements",
                    "done_criteria", "carve_outs", "slot_policy"):
            row[key] = json.dumps(row.get(key))
        row.setdefault("schema_version", 1)
        return row


def test_forms_preview_shape_and_annotation():
    html = _forms_html(_FakeEngine(), {})
    # latest feature form, shape table with actor/gate/artifacts/edges
    assert "feature v5" in html
    for text in ("intake", "plane", "charter-gate", "intake.md",
                 "code-review", "review-subagent", "fix → code-review",
                 "final-review → fix"):
        assert text in html, text
    # assembled vs hard-coded annotation present both ways
    assert "src-assembled" in html and "src-hardcoded" in html
    assert "plane.transition" in html
    # selector reaches other forms/versions
    assert "/forms?form=bugfix" in html
    assert "/forms?form=snippet-review" in html


def test_forms_preview_other_form():
    html = _forms_html(_FakeEngine(), {"form": ["bugfix"]})
    assert "bugfix v4" in html


def test_goal_summary_readable():
    goal = ("# Charter\n\nBuild the thing for humans.\n\n"
            "- scope one\n- scope two\n\nLong agent detail " + "x" * 500)
    html = _goal_summary_html(goal)
    assert "Build the thing for humans." in html
    assert "<li>scope one</li>" in html
    assert "Full charter" in html and "<details" in html
    # summary comes before the collapsed full text
    assert html.index("goal-summary") < html.index("goal-full")


def test_page_nav_has_forms():
    assert 'href="/forms"' in _page("Forms", "<p>x</p>", "forms").decode()


def _latest(engine, form_id="feature"):
    return max((f for f in engine.forms if f["form_id"] == form_id),
               key=lambda f: f["form_version"])


def test_full_assembled_instruction_annotated():
    html = _forms_html(_FakeEngine(), {})
    assert "Full assembled instruction — plane on feature v5" in html
    # role template (hard-coded) + form (assembled) both present in full
    assert "Your role — plane" in html
    assert "Charter requirements" in html
    assert "preview placeholder — no task bound" in html
    assert "What you must not do" in html
    assert "ladder.hot" in html
    # role switch reaches worker template
    worker = _forms_html(_FakeEngine(), {"role": ["worker"]})
    assert "Full assembled instruction — worker" in worker


def test_sequence_diagram_swimlanes():
    engine = _FakeEngine()
    svg = _sequence_diagram_svg(_latest(engine))
    assert "<svg" in svg and "seq-diagram" in svg
    for lane in ("plane", "worker", "review-subagent"):
        assert f">{lane}</text>" in svg
    assert "1. intake" in svg
    assert "FAIL/backward edges:" in svg and "code-review → fix" in svg
    assert "charter-gate" in svg
    assert "Sequence diagram" in _forms_html(engine, {})


def test_editing_preview_and_migration_export_only():
    engine = _FakeEngine()
    original = _latest(engine)
    edited = json.loads(json.dumps(original))
    edited["form_version"] = original["form_version"] + 1
    edited["phases"][0]["task"] = "Execute intake: edited preview."
    assert _validate_edited_form(original, edited) == []
    status, html = _form_edit_preview_html(
        engine, "feature", str(original["form_version"]),
        json.dumps(edited))
    assert status == 200
    assert "nothing was written" in html
    assert "~ intake" in html and "task" in html
    assert "Edited sequence diagram" in html
    assert "/forms/export" in html
    up = _migration_export_sql(original, edited, "up")
    assert "INSERT INTO forms" in up
    assert f"'feature', {edited['form_version']}" in up
    assert "Execute intake: edited preview." in up
    assert "ON CONFLICT (form_id, form_version) DO NOTHING" in up
    assert "no task binding" in up
    down = _migration_export_sql(original, edited, "down")
    assert down.startswith("-- Down")
    assert "DELETE FROM forms" in down


def test_editing_preview_rejects_bad_edits():
    engine = _FakeEngine()
    original = _latest(engine)
    edited = json.loads(json.dumps(original))  # same version: immutable
    edited["phases"][0]["actor"] = "reviewer"  # removed role
    edited["phases"][1]["gate"] = "no-such-gate"
    errors = _validate_edited_form(original, edited)
    assert any("form_version" in e for e in errors)
    assert any("actor" in e for e in errors)
    assert any("not declared in gates" in e for e in errors)
    status, html = _form_edit_preview_html(
        engine, "feature", str(original["form_version"]),
        json.dumps(edited))
    assert status == 400 and "Not exportable" in html
    assert "/forms/export" not in html
    status, _ = _form_edit_preview_html(engine, "feature", "5", "{nope")
    assert status == 400
