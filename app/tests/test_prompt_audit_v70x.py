"""Prompt-audit Part 1 refinements (2027-01-02).

MAJOR findings took the smallest edit; MINOR/LOW took the canonical
home (tool descriptions, form slot_policy, assembly precedence),
except #8 (smallest: template tool list deleted, one assembly line).
"""
import json
from pathlib import Path

from workflow_app.assembly import (
    PRECEDENCE, ROLE_TOOL_NAMES, _format_config, _format_form,
    _format_tool_line,
)
from workflow_app.forms import FAIL_EDGES, form_fail_edges, validate_form
from workflow_app.selftest import template_budget_report

APP_DIR = Path(__file__).resolve().parent.parent


def _templates():
    seeds = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    return {r["name"]: r["template"] for r in seeds["agent_roles"]}


def _latest_forms():
    forms = json.loads((APP_DIR / "seeds" / "forms.json").read_text())["forms"]
    latest = {}
    for form in forms:
        latest[form["form_id"]] = form
    return latest


def test_major_findings_smallest_edits():
    t = _templates()
    # #1 authority phrasing, no callable decide_transition.
    assert "Transition decision is yours; `transition` only executes it. " \
        "No decide_transition tool exists." in t["plane"]
    assert "decide_transition is yours to call" not in t["plane"]
    # #4 harness blocks labelled, incl. ETA and shutdown cron.
    for role in ("plane", "worker"):
        assert "Claude only — Wake + tick routine" in t[role], role
        assert "Claude only — Ladder ascent" in t[role], role
        assert "Codex only — Parallel wait" in t[role], role
        assert "Claude only: clear your wake cron" in t[role], role
        assert "Codex only:" in t[role], role
    assert "Codex only:" in t["scoper"]
    # #5 worker close: plane verifies, stale vocabulary gone.
    assert "plane verifies (closecheck on tool-check gates only)" in t["worker"]
    for stale in ("hash-chaining", "ANCHOR-FAIL", "section-3-1",
                  "closecheck ratifies"):
        assert stale not in t["worker"], stale
        assert stale not in t["plane"], stale


def test_assembly_form_render_actor_gate_fail_edges():
    # #2/#3: form is the pipeline; actor+gate per phase, FAIL edges.
    text = _format_form(_latest_forms()["feature"])
    assert "impl (worker, gate code-review)" in text
    assert "plan-review (review-subagent, gate plan-review)" in text
    assert "human-approval (human, gate plan-approval)" in text
    assert "**FAIL/backward edges (evidence-mandatory):**" in text
    assert "code-review → fix" in text and "fix → code-review" in text
    assert "section-3-1" not in text
    # Canonical edge set is the one plane.transition enforces.
    assert ("code-review", "fix") in FAIL_EDGES
    assert ("fix-handling", "adjudication") in form_fail_edges(
        _latest_forms()["snippet-review"])


def test_canonical_dedup_minor_low():
    t = _templates()
    mcp = (APP_DIR / "src" / "workflow_app" / "mcp_server.py").read_text()
    for role in ("plane", "worker"):
        # #6 one short line; mechanics in tool descriptions.
        assert "Inbox/notices: pending-only reads; ack what you acted on; " \
            "spawn notices never acked." in t[role], role
        assert "CONSUMED is opt-in" not in t[role], role
        # #7 judgment only; budget mechanics in submit_artifact.
        assert "submit_artifact warns" not in t[role], role
        # #14 one line; form slot_policy canonical.
        assert "resolve what you can; escalate per form slot policy" in t[role], role
        # #15 precedence lives in assembly header, not template tail.
        assert "Slotted:" not in t[role], role
        # #16/#17 defect-shaped + version tag gone.
        for stale in ("never sit at 3 minutes overnight",
                      "Shutdown sequence (7.0.6)", "0-token blocked wake"):
            assert stale not in t[role], (role, stale)
    assert "never from transcript mtime" not in t["plane"]
    assert "Both-idle" not in t["plane"]
    assert "artifact_superseded = re-verify" not in t["plane"]
    # #8 smallest: no template tool list.
    assert "What you may call:" not in t["worker"]
    # #10/#11/#19 tool descriptions canonical, stale grants gone.
    for stale in ("worker + reviewer", "reviewer authors/escalates",
                  "a reviewer duty", "TEST_-commits"):
        assert stale not in mcp, stale
    assert "test-commits" in mcp
    assert "Severity derivation is mechanical: open BLOCKER/MAJOR => FAIL" in mcp
    assert "charter line overrides project, project overrides global" in mcp
    # #15 precedence names every layer.
    for layer in ("human order", "gate decision", "form (recorded version)",
                  "charter/goal", "project_notes (boot_state)",
                  "role template", "config", "skill pointer"):
        assert layer in PRECEDENCE, layer


def test_tool_line_generated_from_canonical_names():
    # #8 one line + #9 generated from ROLE_TOOL_NAMES (helper CLI line).
    for role, names in ROLE_TOOL_NAMES.items():
        line = _format_tool_line(role)
        assert line.startswith(
            "Your callable tools are the MCP tools registered for your role:")
        for name in names:
            assert name in line, (role, name)
    helper = _format_tool_line("helper")
    assert "CLI/board operations (human-run): install, init, update, migrate." in helper
    assert "guard_check" not in helper
    assert "resolve_slot" in _format_tool_line("worker")


def test_config_render_only_role_keys():
    config = [
        {"config_key": "ladder.hot", "scope": "global",
         "project_id": None, "config_value": 3},
        {"config_key": "codex_binary_path", "scope": "global",
         "project_id": None, "config_value": ""},
        {"config_key": "artifact_budget_chars", "scope": "global",
         "project_id": None, "config_value": 8000},
    ]
    worker = _format_config(config, "worker")
    assert "ladder.hot" in worker and "artifact_budget_chars" in worker
    assert "codex_binary_path" not in worker
    assert _format_config(config, "helper").startswith("- (no config keys")


def test_new_form_versions_generic_and_real_phase_content():
    latest = _latest_forms()
    assert {k: v["form_version"] for k, v in latest.items()} == {
        "feature": 6, "bugfix": 5, "snippet-review": 5}
    for form_id, form in latest.items():
        validate_form(form)
        blob = json.dumps(form)
        # #12 generic slots: no project-specific conventions/section refs.
        for stale in ("section-3-1", "section-2a", "Vietnamese", "DBML",
                      "surefire", "REPL", "single-PM", "no ROOT"):
            assert stale not in blob, (form_id, stale)
        # #13 real phase content, not boilerplate.
        tasks = [e["task"] for e in form["phases"]]
        evidence = [e["evidence"] for e in form["phases"]]
        assert len(set(tasks)) == len(tasks), form_id
        assert len(set(evidence)) > 3, form_id
        assert not any(t.startswith("Execute ") and t.endswith(".")
                       and len(t) < 30 for t in tasks), form_id
        for entry in form["phases"]:
            assert entry["step_id"].startswith(
                f"{form_id}-v{form['form_version']}-"), entry
            if entry["actor"] == "review-subagent":
                assert "Read-only review" in entry["constraints"]
                assert entry["skill_pointers"] == ["skill:review"]


def test_migration_0058_and_budgets():
    up = (APP_DIR / "migrations"
          / "0058_prompt_audit_templates_forms.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0058_prompt_audit_templates_forms.down.sql").read_text()
    assert "No decide_transition tool exists" in up
    assert "Inbox/notices: pending-only reads" in up
    assert "'feature', 6" in up and "'bugfix', 5" in up
    assert "'snippet-review', 5" in up
    assert "DELETE FROM forms" in down
    assert "decide_transition is yours to call" in down  # restore
    assert template_budget_report(APP_DIR)["warnings"] == []
    t = _templates()
    # Measured refinement: plane 13528->12211, worker 9351->7690 chars.
    assert len(t["plane"]) <= 12211 and len(t["worker"]) <= 7690
