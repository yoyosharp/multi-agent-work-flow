"""Phase 8 tests: scenario suite, eval, selftest, migrate gating.

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 8 is only verified when they run.
Scratch rows use task ids prefixed `test-phase8-` and are deleted in
finally blocks, so the dev DB is left clean.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from workflow_app.config import Config, load_config
from workflow_app.db import connect
from workflow_app.eval import (
    _cleanup_task,
    _satisfy_phase,
    load_scenarios,
    run_eval,
)
from workflow_app.plane import create_task, transition
from workflow_app.roles import declare_role
from workflow_app.seeds import apply_seeds

APP_DIR = Path(__file__).resolve().parent.parent
SEEDS_DIR = APP_DIR / "seeds"
PROJECT = "test-phase8"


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


def _ensure_project(engine) -> None:
    engine.execute(
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )


@requires_db
def test_scenarios_table_and_seed() -> None:
    """Migration 0008 creates the scenarios table; apply_seeds loads 13
    scenarios, idempotently (a second seed run adds none)."""
    engine = connect(load_config().db_dsn)
    try:
        apply_seeds(engine, SEEDS_DIR)
        count = engine.fetchone("SELECT count(*) AS n FROM scenarios")["n"]
        assert count == 13
        forms = engine.fetchone(
            "SELECT count(DISTINCT form_id) AS n FROM scenarios"
        )["n"]
        assert forms == 3
        apply_seeds(engine, SEEDS_DIR)
        assert engine.fetchone("SELECT count(*) AS n FROM scenarios")["n"] == 13
        loaded = load_scenarios(engine)
        assert [s["scenario_id"] for s in loaded] == sorted(
            s["scenario_id"] for s in loaded
        )
    finally:
        engine.close()


@requires_db
def test_eval_full_run_passes() -> None:
    """The whole scenario suite passes against the production transition:
    13 scenarios, every move checked (legal allowed, illegal refused)."""
    engine = connect(load_config().db_dsn)
    try:
        apply_seeds(engine, SEEDS_DIR)
        result = run_eval(engine)
        assert result["scenarios"] == 13, result
        assert result["failed"] == 0, result
        assert result["passed"] == 13
        seed = json.loads((SEEDS_DIR / "scenarios.json").read_text(encoding="utf-8"))
        expected_moves = sum(len(s["moves"]) for s in seed["scenarios"])
        assert result["moves_checked"] == expected_moves
        row = engine.fetchone(
            "SELECT count(*) AS n FROM audit_trail WHERE entity = 'eval' "
            "AND action = 'eval:run'"
        )
        assert row["n"] >= 1
    finally:
        engine.close()


@requires_db
def test_duplicate_phase_second_test_result_review_reachable() -> None:
    """The duplicate-phase fix: the feature form's test-result-review occurs
    twice (after unit-test and again after smoke-test, form v2). The second
    occurrence must be reachable — the old ``names.index`` always resolved
    the first one, so the second was unreachable."""
    engine = connect(load_config().db_dsn)
    task_id = "test-phase8-dup-phase"
    try:
        _ensure_project(engine)
        plane = declare_role(engine, "plane", pid=999992, harness="pytest", project_id=PROJECT)
        create_task(engine, "feature", "dup phase check", PROJECT,
                    task_id=task_id, agent_id=plane["agent_id"])
        form = engine.fetchone(
            "SELECT phases, gates, artifacts FROM forms WHERE form_id = 'feature' "
            "ORDER BY form_version DESC LIMIT 1"
        )
        form = {"phases": json.loads(form["phases"]), "gates": json.loads(form["gates"]),
                "artifacts": json.loads(form["artifacts"])}
        for target in (
            "plan", "plan-review", "human-approval", "impl", "code-review", "fix",
            "unit-test", "test-result-review", "smoke-test", "test-result-review",
        ):
            current = engine.fetchone(
                "SELECT phase FROM tasks WHERE task_id = %s", (task_id,)
            )["phase"]
            _satisfy_phase(engine, task_id, form, current, "full")
            result = transition(engine, task_id, phase=target, agent_id=plane["agent_id"])
            assert result["phase"] == target
        # The second test-result-review lands with the form's declared
        # status for that phase.
        declared = next(
            p["status"] for p in form["phases"] if p["phase"] == "test-result-review"
        )
        assert result["status"] == declared
    finally:
        _cleanup_task(engine, task_id)
        engine.close()


@requires_db
def test_mcp_contract_check() -> None:
    """The MCP contract: exactly the 37 decided tools (each with an object
    inputSchema) and the role + assembled resources serving, including the
    task-scoped assembled resource."""
    from workflow_app.selftest import EXPECTED_TOOLS, _mcp_contract

    assert len(EXPECTED_TOOLS) == 37
    assert "pending_area" in EXPECTED_TOOLS
    result = _mcp_contract(Config(db_dsn=load_config().db_dsn))
    assert result["tools"] == 37, result
    assert result["resources_checked"] == 10, result
    assert result["failures"] == [], result


@requires_db
def test_update_gate_blocks_on_failed_eval(monkeypatch) -> None:
    """``update`` runs the eval after seeding and exits non-zero when it
    fails (the version transition is blocked); it exits 0 when it passes.
    The eval itself is monkeypatched here — the real suite is covered by
    test_eval_full_run_passes; this tests the gate, not the scenarios."""
    import workflow_app.eval as eval_module
    import workflow_app.selftest as selftest_module
    from workflow_app.cli import cmd_update

    monkeypatch.setattr(selftest_module, "record_verification", lambda *a, **k: False)

    monkeypatch.setattr(
        eval_module, "run_eval",
        lambda engine: {
            "scenarios": 1, "passed": 0, "failed": 1, "moves_checked": 1,
            "failures": ["fake: the gate must block"],
        },
    )
    assert cmd_update(argparse.Namespace()) == 1

    monkeypatch.setattr(
        eval_module, "run_eval",
        lambda engine: {
            "scenarios": 1, "passed": 1, "failed": 0, "moves_checked": 1,
            "failures": [],
        },
    )
    assert cmd_update(argparse.Namespace()) == 0


@requires_db
def test_selftest_compact_eval() -> None:
    """The receipt records the compact eval (no per-scenario detail)."""
    from workflow_app.selftest import compact_eval

    compact = compact_eval({
        "scenarios": 13, "passed": 13, "failed": 0, "moves_checked": 42,
        "failures": [], "results": [{"scenario_id": "x"}],
    })
    assert compact == {
        "scenarios": 13, "passed": 13, "failed": 0, "moves_checked": 42,
        "failures": [],
    }
    assert "results" not in compact
