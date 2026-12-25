"""v7.0.5 tests: decisiveness protocol (form v1 slot policy, escalation
check on agent surfacing, human fill never refused, ledger), Codex .ps1
hook schema, board Stitch baseline (status strip, pill dots, dark
palette, ledger section), version 7.0.5.

Needs a live Postgres for DB tests; skipped when unreachable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app import __version__
from workflow_app.board import _dashboard_html, _page, _status_pill
from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.decisiveness import ledger_rows, resolve_slot
from workflow_app.plane import create_task
from workflow_app.roles import declare_role
from workflow_app.tools import get_form
from workflow_app.worker import ask_qa

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-v705-project"


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="no local Postgres")


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    yield eng
    for table in ("slot_resolutions", "slot_attempts", "qa", "inbox",
                  "notices", "worklog", "decisions", "claims", "artifacts",
                  "reviews"):
        eng.execute(
            f"DELETE FROM {table} WHERE task_id LIKE 'test-v705-%'")
    eng.execute("DELETE FROM agents WHERE task_id LIKE 'test-v705-%'")
    eng.execute("DELETE FROM tasks WHERE task_id LIKE 'test-v705-%'")
    eng.close()


def _task(engine, task_id: str, form_id: str = "feature") -> dict:
    return create_task(engine, form_id, f"test {task_id}", PROJECT,
                       task_id=task_id)


def _agent(engine, role: str, pid: int, task_id: str) -> str:
    row = declare_role(engine, role, pid=pid, harness="claude",
                       task_id=task_id)
    return row["agent_id"]


# --- version + form v1 ------------------------------------------------------

def test_version_is_706():
    assert __version__ == "7.0.6"


@requires_db
def test_latest_form_carries_slot_policy(engine):
    feature = get_form(engine, "feature")
    assert feature["form_version"] == 4  # v4 carries the v1 slot policy on
    v1 = get_form(engine, "feature", 1)
    assert v1["slot_policy"] == feature["slot_policy"]
    policy = feature["slot_policy"]
    assert policy["Q"]["agent_resolvable_first"] is True
    assert policy["D"]["human_triggers"] == [
        "tied-qn-unsettled", "irreversible", "high-risk"]
    snippet = get_form(engine, "snippet-review")
    # Snippet-review Fn stays human-final.
    assert snippet["slot_policy"]["F"]["agent_resolvable_first"] is False
    v0 = get_form(engine, "feature", 0)
    assert not v0.get("slot_policy")


@requires_db
def test_new_task_takes_latest_form_v4(engine):
    task = _task(engine, "test-v705-formv1")
    assert task["form_version"] == 4


# --- decisiveness enforcement ------------------------------------------------

@requires_db
def test_ask_qa_refused_without_attempts_then_allowed(engine):
    task_id = "test-v705-askqa"
    _task(engine, task_id)
    worker = _agent(engine, "worker", 995001, task_id)
    with pytest.raises(ValueError, match="agent-resolvable first"):
        ask_qa(engine, task_id, "which sort order?", agent_id=worker,
               slot_ref="1")
    # Worker attempt alone is not enough; plane must attempt too.
    resolve_slot(engine, task_id, "Q", "1", "failed",
                 "checked charter + code, no sort spec",
                 evidence="brief-impl.md, grep sort", agent_id=worker)
    with pytest.raises(ValueError, match="missing: plane"):
        ask_qa(engine, task_id, "which sort order?", agent_id=worker,
               slot_ref="1")
    resolve_slot(engine, task_id, "Q", "1", "failed",
                 "no cross-task precedent", evidence="task list scan")
    row = ask_qa(engine, task_id, "which sort order?", agent_id=worker,
                 slot_ref="1")
    assert row["status"] == "OPEN"


@requires_db
def test_ask_qa_human_only_info_surfaces_immediately(engine):
    task_id = "test-v705-humanonly"
    _task(engine, task_id)
    worker = _agent(engine, "worker", 995002, task_id)
    row = ask_qa(engine, task_id, "which colour do you prefer?",
                 agent_id=worker, slot_ref="1",
                 human_trigger="human-only-info")
    assert row["status"] == "OPEN"


@requires_db
def test_self_resolution_ledger_and_evidence_required(engine):
    task_id = "test-v705-resolve"
    _task(engine, task_id)
    worker = _agent(engine, "worker", 995003, task_id)
    with pytest.raises(ValueError, match="requires evidence"):
        resolve_slot(engine, task_id, "D", "2", "resolved",
                     "cache TTL", resolution="60s", agent_id=worker)
    result = resolve_slot(
        engine, task_id, "D", "2", "resolved", "cache TTL",
        resolution="60s, reversible config", evidence="config ladder.hot",
        confidence="high", agent_id=worker)
    assert result["resolution"]["resolved_by"] == "worker"
    assert result["resolution"]["status"] == "adopted"
    rows = ledger_rows(engine, task_id=task_id, resolved_by="worker")
    assert len(rows) == 1 and rows[0]["confidence"] == "high"
    with pytest.raises(ValueError, match="confidence"):
        resolve_slot(engine, task_id, "D", "3", "resolved", "x",
                     resolution="y", evidence="z", confidence="sure",
                     agent_id=worker)


@requires_db
def test_escalate_triggers_and_refusal(engine):
    task_id = "test-v705-escalate"
    _task(engine, task_id)
    worker = _agent(engine, "worker", 995004, task_id)
    # Dn without attempts and without trigger: refused.
    with pytest.raises(ValueError, match="agent-resolvable first"):
        resolve_slot(engine, task_id, "D", "1", "escalate",
                     "drop the column?", agent_id=worker)
    # Irreversible Dn always surfaces.
    result = resolve_slot(engine, task_id, "D", "1", "escalate",
                          "drop the column?", human_trigger="irreversible",
                          agent_id=worker)
    assert result["resolution"]["status"] == "escalated"
    # Contested Fn surfaces; uncontested needs attempts.
    with pytest.raises(ValueError, match="agent-resolvable first"):
        resolve_slot(engine, task_id, "F", "1", "escalate",
                     "finding F1", agent_id=worker)
    result = resolve_slot(engine, task_id, "F", "1", "escalate",
                          "finding F1 contested",
                          human_trigger="contested", agent_id=worker)
    assert result["resolution"]["status"] == "escalated"


@requires_db
def test_snippet_review_fn_escalates_without_attempts(engine):
    task_id = "test-v705-snippet"
    _task(engine, task_id, form_id="snippet-review")
    worker = _agent(engine, "worker", 995005, task_id)
    result = resolve_slot(engine, task_id, "F", "1", "escalate",
                          "adjudicate finding", agent_id=worker)
    assert result["resolution"]["status"] == "escalated"


@requires_db
def test_human_slot_fill_never_refused_and_recorded(engine):
    from workflow_app.board import _submit_slots

    task_id = "test-v705-humanfill"
    _task(engine, task_id)
    worker = _agent(engine, "worker", 995006, task_id)
    qa = ask_qa(engine, task_id, "preference?", agent_id=worker,
                slot_ref="1", human_trigger="human-only-info")
    _submit_slots(engine, task_id, {f"qa_{qa['qa_id']}": "blue"})
    rows = ledger_rows(engine, task_id=task_id, resolved_by="human")
    assert rows and rows[0]["resolution"] == "blue"


# --- Codex .ps1 hook schema ---------------------------------------------------

def test_codex_ps1_hook_schema_and_bom():
    raw = (APP_DIR / "bootstrap/hooks/domain-guard-codex.ps1").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM preserved
    text = raw.decode("utf-8-sig")
    assert "if ($Decision -eq 'allow') {" in text
    assert '"permissionDecision":"allow"' not in text
    assert "permissionDecision = 'deny'" in text
    assert "permissionDecisionReason" in text
    assert '{"decision":"allow"}' not in text
    assert "decision = 'deny'" not in text


# --- board Stitch baseline -----------------------------------------------------

def test_pill_has_dot_and_dark_palette():
    assert '<span class="dot"></span>IN_PROGRESS' in _status_pill("IN_PROGRESS")
    page = _page("Dashboard", "<p>x</p>", active="dashboard").decode()
    assert 'data-theme="light"' in page
    assert "Dark theme" in page
    assert 'html[data-theme="dark"]' in page
    assert "#0B0F17" in page  # Stitch dark canvas
    assert "http://" not in page and "https://" not in page  # no external assets


@requires_db
def test_dashboard_status_strip_ledger_and_summary_dl(engine):
    _task(engine, "test-v705-board")
    html = _dashboard_html(engine, {})
    assert 'class="status-strip"' in html
    assert "Plane " in html and "Living workers:" in html
    assert "Pending gates:" in html and "Needs review:" in html
    assert "Decisiveness ledger" in html
    assert "ledger_resolver" in html
    assert "Control-plane summary" in html
    assert 'class="summary-dl"' in html
    assert "<dt>Purpose</dt>" in html


def test_worker_template_and_command_carry_ladder():
    seeds = json.loads((APP_DIR / "seeds/agent_roles.json").read_text())
    worker = next(r["template"] for r in seeds["agent_roles"]
                  if r["name"] == "worker")
    command = (APP_DIR / "bootstrap/commands/worker.md").read_text()
    for text in (worker, command):
        assert "HOT" in text and "3 minutes" in text
        assert "WATCH" in text and "10" in text
        assert "BACKOFF_AFTER 3" in text
        assert "IDLE cap" in text and "30 minutes" in text
        assert "Re-register" in text
        assert "delete" in text.lower() and "phase ends" in text
    migration = (APP_DIR / "migrations/0022_decisiveness.up.sql").read_text()
    assert "ladder discipline, same as the plane" in migration
