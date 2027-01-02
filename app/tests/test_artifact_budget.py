"""Artifact-budget tests (2026-12-21).

Layers 1+2: template discipline in plane+worker seeds (point first,
evidence by pointer, stated size budget, self-check, NOT-VERIFIED
honesty; no hard size constants in the template) and a mechanical
check in submit_artifact that warns — never refuses — over the
configured artifact_budget_chars (project row overrides global,
charter line overrides both).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.roles import declare_role
from workflow_app.worker import claim, submit_artifact

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-artifact-budget"
NODE = "test-artifact-budget-node"

# Slimmed mechanical clauses (2026-12-23, fix-plan C12; migration 0036).
CLAUSES = (
    "Artifact budget: point first",
    "first line = verdict/decision",
    "evidence by pointer",
    "verbatim gate tail only where B1 requires it",
    "cut any bullet that changes no decision and proves no claim",
    "NOT-VERIFIED, never padded",
)


def _templates() -> dict[str, str]:
    seeds = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    return {r["name"]: r["template"] for r in seeds["agent_roles"]}


def test_artifact_budget_block_in_plane_and_worker_seeds_only():
    templates = _templates()
    for role in ("plane", "worker"):
        for clause in CLAUSES:
            assert clause in templates[role], (role, clause)
    for role in ("helper", "scoper"):
        assert "Artifact budget:" not in templates[role], role


def test_artifact_budget_mechanics_in_tool_description():
    src = (APP_DIR / "src" / "workflow_app" / "mcp_server.py").read_text()
    for clause in ("charter line overrides project, project overrides global",
                   "warn, not refusal", "trim and resubmit"):
        assert clause in src, clause


def test_artifact_budget_no_hard_size_constants_in_template():
    for role in ("plane", "worker"):
        template = _templates()[role]
        block = template[template.index("Artifact budget:"):]
        assert not re.search(r"\d+\s*(chars|characters|KB|bytes)\b", block), role


def test_artifact_budget_in_migration_0029():
    up = (APP_DIR / "migrations" / "0029_artifact_budget.up.sql").read_text()
    down = (APP_DIR / "migrations" / "0029_artifact_budget.down.sql").read_text()
    assert "NOT LIKE '%Artifact budget: every artifact is read%" in up
    assert "'artifact_budget_chars', 'global'" in up
    assert "DELETE FROM config" in down
    # Slimmed clauses ride migration 0036 (up installs, down searches).
    up36 = (APP_DIR / "migrations"
            / "0036_signals_tick_slim_templates.up.sql").read_text()
    down36 = (APP_DIR / "migrations"
              / "0036_signals_tick_slim_templates.down.sql").read_text()
    for clause in CLAUSES:
        assert clause in up36, clause
        assert clause in down36, clause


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


def _setup(engine, task_id: str, phase: str = "charter",
           goal: str = "test task", budget: int = 100) -> str:
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT, PROJECT),
    )
    engine.execute(
        """INSERT INTO config (config_key, scope, project_id, config_value)
           VALUES ('artifact_budget_chars', 'project', %s, %s)
           ON CONFLICT DO NOTHING""",
        (PROJECT, json.dumps(budget)),
    )
    engine.execute(
        "UPDATE config SET config_value = %s WHERE config_key = "
        "'artifact_budget_chars' AND scope = 'project' AND project_id = %s",
        (json.dumps(budget), PROJECT),
    )
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version,
                              status, phase, goal)
           VALUES (%s, %s, 'bugfix', 0, 'PLANNED', %s, %s)""",
        (task_id, PROJECT, phase, goal),
    )
    worker_id = declare_role(engine, "worker", task_id=task_id,
                             pid=99201, harness="test")["agent_id"]
    claim(engine, task_id, phase, ["impl"], "budget evidence",
          agent_id=worker_id)
    return worker_id


def _cleanup(engine, task_id: str, worker_id: str | None) -> None:
    for table in ("claims", "notices", "inbox", "artifacts", "worklog"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    if worker_id:
        engine.execute("DELETE FROM agents WHERE agent_id = %s", (worker_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))
    engine.execute(
        "DELETE FROM config WHERE config_key = 'artifact_budget_chars' "
        "AND scope = 'project' AND project_id = %s", (PROJECT,))
    engine.execute(
        "DELETE FROM project_locations WHERE project_id = %s", (PROJECT,))
    engine.execute("DELETE FROM nodes WHERE node_id = %s", (NODE,))


@requires_db
def test_submit_artifact_warns_over_budget_and_silent_under():
    engine = connect(load_config().db_dsn)
    task_id, worker_id = "test-artifact-budget-1", None
    try:
        worker_id = _setup(engine, task_id)
        over = submit_artifact(
            engine, task_id, "brief-impl.md",
            content_ref="# verdict\n" + "x" * 200, agent_id=worker_id)
        assert over["artifact_budget_chars"] == 100
        assert over["artifact_size_chars"] == len("# verdict\n" + "x" * 200)
        assert "over the 100-char budget" in over["warning"]
        assert "not refused" in over["warning"]
        # Recorded despite the warning.
        row = engine.fetchone(
            "SELECT content_ref FROM artifacts WHERE task_id = %s", (task_id,))
        assert row is not None and "verdict" in row["content_ref"]

        under = submit_artifact(
            engine, task_id, "brief-impl.md",
            content_ref="# ok\nshort", agent_id=worker_id)
        assert "warning" not in under
        assert "artifact_size_chars" not in under
    finally:
        _cleanup(engine, task_id, worker_id)
        engine.close()


@requires_db
def test_submit_artifact_evidence_may_exceed_warning_only():
    engine = connect(load_config().db_dsn)
    task_id, worker_id = "test-artifact-budget-2", None
    try:
        worker_id = _setup(engine, task_id, phase="manual-test")
        row = submit_artifact(
            engine, task_id, "evidence-api.md",
            content_ref="# evidence\n" + "log line\n" * 100,
            agent_id=worker_id)
        assert "warning" in row  # warned, not refused
        assert row["name"] == "evidence-api.md"
    finally:
        _cleanup(engine, task_id, worker_id)
        engine.close()


@requires_db
def test_submit_artifact_file_ref_refused_and_charter_override(tmp_path: Path):
    engine = connect(load_config().db_dsn)
    task_id, worker_id = "test-artifact-budget-3", None
    try:
        worker_id = _setup(engine, task_id)
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "brief-impl.md").write_text("# verdict\n" + "y" * 300)
        engine.execute(
            "INSERT INTO nodes (node_id) VALUES (%s) "
            "ON CONFLICT (node_id) DO NOTHING", (NODE,))
        engine.execute(
            """INSERT INTO project_locations (project_id, node_id, repo, harness)
               VALUES (%s, %s, %s, 'test')
               ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo""",
            (PROJECT, NODE, str(repo)),
        )
        with pytest.raises(ValueError, match="inline only"):
            submit_artifact(engine, task_id, "brief-impl.md",
                            content_ref="brief-impl.md", agent_id=worker_id)
        row = submit_artifact(engine, task_id, "brief-impl.md",
                              content_ref="# verdict\n" + "y" * 300,
                              agent_id=worker_id)
        assert row["artifact_size_chars"] == len("# verdict\n" + "y" * 300)
        assert "warning" in row
    finally:
        _cleanup(engine, task_id, worker_id)
        engine.close()

    # Charter line overrides the project config budget.
    engine = connect(load_config().db_dsn)
    task_id, worker_id = "test-artifact-budget-4", None
    try:
        worker_id = _setup(
            engine, task_id,
            goal="charter\nartifact_budget_chars: 10000\ncriteria")
        row = submit_artifact(
            engine, task_id, "brief-impl.md",
            content_ref="# verdict\n" + "x" * 500, agent_id=worker_id)
        assert "warning" not in row
    finally:
        _cleanup(engine, task_id, worker_id)
        engine.close()
