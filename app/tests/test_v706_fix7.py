"""v7.0.6 fix7: project_notes standing guidance + conftest tightening.

project_notes (2027-01-01): recognized project-scoped config key.
Plane writes via load_config APPEND (dedupe exact repeats, cap total,
legacy string row reads as one note); every agent in the project
receives it via declare_role boot_state and task assembled instruction.
Helper gets no project's notes unless explicitly bound to it.

Conftest: a bare shell WORKFLOW_DB_DSN is refused, not trusted; only
WORKFLOW_ALLOW_REAL_DB_TESTS=1 or a database actually named
workflow_selftest may run the destructive suite. The default DSN
(localhost/workflow) is refused too — that is a real deployment shape.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from workflow_app.assembly import compose_assembled_instruction
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.plane import create_task, load_config_tool
from workflow_app.project_notes import MAX_PROJECT_NOTES_CHARS
from workflow_app.roles import boot_state, declare_role

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT = "test-fix7-project"
OTHER = "test-fix7-other"
PREFIX = "test-fix7-"


def _db():
    try:
        e = connect(load_config().db_dsn)
        ok = e.health().get("ok")
        e.close()
        return bool(ok)
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db(), reason="no local Postgres")


@pytest.fixture()
def engine():
    e = connect(load_config().db_dsn)
    for project in (PROJECT, OTHER):
        e.execute(
            "INSERT INTO projects (project_id,name) VALUES (%s,%s) "
            "ON CONFLICT DO NOTHING", (project, project))
        e.execute(
            "DELETE FROM config WHERE scope='project' AND project_id=%s "
            "AND config_key='project_notes'", (project,))
    yield e
    for t in ("notices", "inbox", "worklog", "claims", "artifacts",
              "reviews", "decisions", "qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'fix7%' "
              "OR agent_id LIKE 'claude:9971%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    e.execute(
        "DELETE FROM config WHERE scope='project' AND project_id IN (%s,%s) "
        "AND config_key='project_notes'", (PROJECT, OTHER))
    e.close()


def _notes(engine, project=PROJECT):
    return load_config_tool(
        engine, project_id=project, config_key="project_notes")["value"]


def _write(engine, value, project=PROJECT):
    return load_config_tool(
        engine, project_id=project, config_key="project_notes",
        config_value=value)


@requires_db
def test_project_notes_append_dedupe_legacy_and_cap(engine):
    # Legacy live-row shape: plain string value.
    engine.execute(
        "INSERT INTO config (config_key,scope,project_id,config_value,"
        "updated_at) VALUES ('project_notes','project',%s,%s,%s)",
        (PROJECT, json.dumps("never run pytest against the live DB"),
         now_epoch()))
    assert _notes(engine) == ["never run pytest against the live DB"]

    # Append, never replace.
    out = _write(engine, "use workflow-app selftest for the suite")
    assert out["scope"] == "project"
    assert out["value"] == [
        "never run pytest against the live DB",
        "use workflow-app selftest for the suite",
    ]
    # Exact repeat (modulo surrounding whitespace) dedupes.
    _write(engine, "  never run pytest against the live DB  ")
    assert len(_notes(engine)) == 2
    # A list write appends each, deduping within itself too.
    _write(engine, ["third note", "third note", "fourth note"])
    assert _notes(engine)[-2:] == ["third note", "fourth note"]

    # Audit trail records the writes as config updates.
    audit = engine.fetchone(
        "SELECT COUNT(*) AS n FROM audit_trail WHERE entity='config' "
        "AND entity_id=%s AND action='update'",
        (f"project/{PROJECT}/project_notes",))
    assert audit["n"] >= 3

    # Cap: refused clearly, nothing written/truncated.
    before = _notes(engine)
    with pytest.raises(ValueError, match="over the .* cap"):
        _write(engine, "x" * (MAX_PROJECT_NOTES_CHARS + 1))
    assert _notes(engine) == before

    # Project scope only; empty/malformed writes refused.
    with pytest.raises(ValueError, match="project-scoped"):
        load_config_tool(engine, config_key="project_notes",
                         config_value="global guidance")
    with pytest.raises(ValueError, match="non-empty note"):
        _write(engine, "   ")
    with pytest.raises(ValueError, match="must be a note string"):
        _write(engine, {"note": "nope"})


@requires_db
def test_project_notes_boot_state_and_assembled_delivery(engine):
    _write(engine, "never run pytest against the live DB")
    _write(engine, "other project secret guidance", project=OTHER)
    tid = PREFIX + "task"
    create_task(engine, "feature", "fix7 task", PROJECT, task_id=tid)

    # Plane: declared project delivers its notes only.
    plane = declare_role(engine, "plane", pid=997101, harness="claude",
                         project_id=PROJECT)
    plane_boot = boot_state(engine, plane)
    assert plane_boot["project_notes"] == [
        "never run pytest against the live DB"]
    assert plane_boot["project_notes_project_id"] == PROJECT

    # Worker: declared task's project delivers, even with no declared
    # project_id on the agent row.
    worker = declare_role(engine, "worker", pid=997102, harness="claude",
                          task_id=tid)
    worker_boot = boot_state(engine, worker)
    assert worker_boot["project_notes"] == [
        "never run pytest against the live DB"]
    assert worker_boot["project_notes_project_id"] == PROJECT

    # Helper: unscoped — no leak without an explicit project; explicit
    # binding project delivers that project's notes only.
    helper_boot = boot_state(engine, {"role": "helper", "project_id": None,
                                      "task_id": None, "node_id": None})
    assert helper_boot["project_notes"] == []
    bound_boot = boot_state(engine, {"role": "helper", "project_id": OTHER,
                                     "task_id": None, "node_id": None})
    assert bound_boot["project_notes"] == ["other project secret guidance"]

    # Assembled task instruction: pointer only (boot_state is the
    # canonical delivery, prompt-audit #20); notes not re-rendered.
    text = compose_assembled_instruction(engine, "worker", tid)
    assert "## Project guidance (project_notes)" in text
    assert "boot_state.project_notes" in text
    assert "never run pytest against the live DB" not in text
    assert "other project secret guidance" not in text
    assert "- project_notes [" not in text
    assert text.index("## Project guidance") < text.index(
        "## 2. Your task and form")

    # Role-only assembly has no project context: no notes ride there
    # (boot_state is the delivery path).
    role_only = compose_assembled_instruction(engine, "plane")
    assert "never run pytest against the live DB" not in role_only


def test_project_notes_templates_and_migration():
    data = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    templates = {r["name"]: r["template"] for r in data["agent_roles"]}
    assert "boot_state.project_notes is standing project guidance" \
        in templates["plane"]
    assert "load_config(project_id,'project_notes',note)" \
        in templates["plane"]
    assert "project_notes is standing project guidance" \
        in templates["worker"]
    up = (APP_DIR / "migrations"
          / "0055_project_notes_guidance_templates.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0055_project_notes_guidance_templates.down.sql").read_text()
    assert "project_notes" in up and "project_notes" in down


# --- conftest guard ---------------------------------------------------------

def _conftest_module():
    spec = importlib.util.spec_from_file_location(
        "workflow_tests_conftest", APP_DIR / "tests" / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_conftest_guard_decision():
    guard = _conftest_module()
    scratch = "postgresql://workflow@localhost:5432/workflow_selftest"
    assert guard._guard_refusal(scratch, allow_real=False) is None
    assert guard._guard_refusal(
        "postgresql://workflow@localhost:5432/workflow",
        allow_real=True) is None
    # Bare shell DSN to a real DB: refused, not trusted.
    assert guard._guard_refusal(
        "postgresql://workflow@localhost:5432/workflow",
        allow_real=False) is not None
    # "selftest" substring outside the database name does not pass.
    assert guard._guard_refusal(
        "postgresql://selftest@localhost:5432/workflow?x=selftest",
        allow_real=False) is not None
    # Default DSN shape (no config at all): refused.
    assert guard._guard_refusal(
        "postgresql://workflow@localhost:5432/workflow",
        allow_real=False) is not None
    # Socket DSN + keyword DSN database-name parsing.
    assert guard._database_name(
        "postgresql://workflow@/workflow_selftest?host=/tmp") \
        == "workflow_selftest"
    assert guard._database_name("host=localhost dbname=workflow") \
        == "workflow"
    assert guard._guard_refusal("", allow_real=False) is not None


def _pytest_collect(env_extra):
    env = dict(os.environ)
    cleared = {
        "db_url", "db_username", "db_password", "workflow_db_dsn",
        "workflow_allow_real_db_tests", "workflow_dotenv_path",
    }
    for key in list(env):
        if key.lower() in cleared:
            env.pop(key, None)
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_phase0.py",
         "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=str(APP_DIR), env=env, capture_output=True, text=True,
        timeout=120)


def test_bare_shell_dsn_and_default_dsn_refuse_collection():
    absent = "/nonexistent/workflow-selftest.env"
    # Bare shell DSN to a non-scratch DB.
    r = _pytest_collect({
        "WORKFLOW_DOTENV_PATH": absent,
        "WORKFLOW_DB_DSN": "postgresql://workflow@localhost:5432/workflow",
    })
    assert r.returncode != 0
    assert "refusing to run the test suite" in (r.stdout + r.stderr)
    # No DSN/config at all: default localhost/workflow is refused too.
    r = _pytest_collect({"WORKFLOW_DOTENV_PATH": absent})
    assert r.returncode != 0
    assert "refusing to run the test suite" in (r.stdout + r.stderr)
