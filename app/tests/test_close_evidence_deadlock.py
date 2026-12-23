"""Close-evidence deadlock regression tests (2026-12-23).

Ratify demanded previous-phase close evidence for every phase, but only
tool-check gates produce gate-command evidence: a plan phase (human
decision) transitioned to impl deadlocked every later claim, and
closecheck (current-phase-only, holding claim required) could not repay
the debt. Fixes: ratify scopes the demand to tool-check previous
phases, transition refuses leaving a tool-check phase without evidence,
closecheck(phase=...) records earlier-phase evidence (recovery).
"""

from __future__ import annotations

import json

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.plane import closecheck, ratify, transition

PROJECT = "national-asset-income-db"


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


def _task(engine, task_id, phase, status="IN_PROGRESS", form_id="feature"):
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version, status, phase, goal)
           VALUES (%s, %s, %s, 1, %s, %s, 'deadlock test')""",
        (task_id, PROJECT, form_id, status, phase))


def _artifact(engine, task_id, name, phase):
    engine.execute(
        """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
           VALUES (%s, %s, %s, 'document', true, '')""", (task_id, name, phase))


def _claim(engine, task_id, phase, status="DECLARED", tokens=None):
    row = engine.fetchone(
        """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status, reason)
           VALUES (%s, 'test:deadlock', %s, %s, %s, 'evidence') RETURNING claim_id""",
        (task_id, phase, json.dumps(tokens or ["src"]), status))
    return row["claim_id"]


def _prereqs(engine, task_id):
    _artifact(engine, task_id, "brief-impl.md", "charter")
    _artifact(engine, task_id, "impl-commits", "impl")
    _artifact(engine, task_id, "TEST_-commits", "unit-test")
    engine.execute(
        """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings, created_at)
           VALUES (%s, 'section-3-1', 'test', 'PASS', '[]', 0)""", (task_id,))


def _evidence():
    return {
        "gate_command": {"command": "make test", "exit_code": 0, "output": "ok\n"},
        "diff": {"files": ["src/x.py"]},
        "excerpts": [],
    }


def _cleanup(engine, task_id):
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


@requires_db
def test_ratify_human_gate_previous_phase_needs_no_close_evidence():
    engine = connect(load_config().db_dsn)
    try:
        _task(engine, "test-deadlock-human", "impl")
        _artifact(engine, "test-deadlock-human", "brief-impl.md", "charter")
        _claim(engine, "test-deadlock-human", "plan", status="RELEASED")
        claim_id = _claim(engine, "test-deadlock-human", "impl")
        result = ratify(engine, claim_id)
        assert result["ratified"] is True
        assert result["checks"]["gate_command"]["ok"] is True
        assert "human decision" in result["checks"]["gate_command"]["reason"]
    finally:
        _cleanup(engine, "test-deadlock-human")
        engine.close()


@requires_db
def test_ratify_tool_check_previous_phase_without_evidence_fails():
    engine = connect(load_config().db_dsn)
    try:
        _task(engine, "test-deadlock-tool", "test-result-review", status="IN_REVIEW")
        _prereqs(engine, "test-deadlock-tool")
        _claim(engine, "test-deadlock-tool", "unit-test", status="RELEASED")
        claim_id = _claim(engine, "test-deadlock-tool", "test-result-review")
        result = ratify(engine, claim_id)
        assert result["ratified"] is False
        assert result["checks"]["gate_command"]["ok"] is False
        assert "closecheck" in result["checks"]["gate_command"]["reason"]
        assert "phase='unit-test'" in result["checks"]["gate_command"]["reason"]
    finally:
        _cleanup(engine, "test-deadlock-tool")
        engine.close()


@requires_db
def test_transition_from_tool_check_without_evidence_refuses_then_passes():
    engine = connect(load_config().db_dsn)
    try:
        _task(engine, "test-deadlock-trans", "unit-test", status="IN_REVIEW")
        _prereqs(engine, "test-deadlock-trans")
        _claim(engine, "test-deadlock-trans", "unit-test", status="EXECUTING")
        with pytest.raises(ValueError, match="closecheck"):
            transition(engine, "test-deadlock-trans", "test-result-review")
        checked = closecheck(engine, "test-deadlock-trans", _evidence())
        assert checked["passed"] is True and checked["phase"] == "unit-test"
        moved = transition(engine, "test-deadlock-trans", "test-result-review")
        assert moved["phase"] == "test-result-review"
    finally:
        _cleanup(engine, "test-deadlock-trans")
        engine.close()


@requires_db
def test_closecheck_earlier_phase_recovers_idempotently():
    engine = connect(load_config().db_dsn)
    try:
        # Task already advanced past unit-test with no evidence recorded.
        _task(engine, "test-deadlock-recover", "test-result-review", status="IN_REVIEW")
        _prereqs(engine, "test-deadlock-recover")
        _claim(engine, "test-deadlock-recover", "unit-test", status="RELEASED")
        first = closecheck(engine, "test-deadlock-recover", _evidence(),
                           phase="unit-test")
        assert first["passed"] is True and first["phase"] == "unit-test"
        second = closecheck(engine, "test-deadlock-recover", _evidence(),
                            phase="unit-test")
        assert second["passed"] is True  # idempotent
        audits = engine.fetchone(
            """SELECT count(*) AS n FROM audit_trail WHERE entity = 'task'
               AND entity_id = %s AND action = 'closecheck:unit-test:pass'""",
            ("test-deadlock-recover",))
        assert audits["n"] >= 2
        # Later / unknown phases refused.
        with pytest.raises(ValueError, match="later than"):
            closecheck(engine, "test-deadlock-recover", _evidence(),
                       phase="manual-test")
        with pytest.raises(ValueError, match="not in form"):
            closecheck(engine, "test-deadlock-recover", _evidence(),
                       phase="nope-phase")
        # Post-recovery the next claim ratifies.
        claim_id = _claim(engine, "test-deadlock-recover", "test-result-review")
        assert ratify(engine, claim_id)["ratified"] is True
    finally:
        _cleanup(engine, "test-deadlock-recover")
        engine.close()
