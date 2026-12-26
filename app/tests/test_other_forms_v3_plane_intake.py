"""Bugfix v3 / snippet-review v3: intake+charter plane-owned, as feature v4."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.forms import validate_form
from workflow_app.plane import create_task
from workflow_app.roles import declare_role
from workflow_app.worker import claim, submit_artifact

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-other-v3-project"
PREFIX = "test-other-v3-"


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
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT, PROJECT),
    )
    yield eng
    for table in ("notices", "inbox", "worklog", "claims", "artifacts",
                  "reviews", "decisions", "qa"):
        eng.execute(f"DELETE FROM {table} WHERE task_id LIKE '{PREFIX}%'")
    eng.execute("DELETE FROM agents WHERE agent_id LIKE 'test:988%'")
    eng.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    eng.close()


def test_v3_forms_assign_intake_charter_to_plane() -> None:
    forms = json.loads((APP_DIR / "seeds" / "forms.json").read_text())["forms"]
    bugfix = next(f for f in forms
                  if f["form_id"] == "bugfix" and f["form_version"] == 3)
    review = next(f for f in forms
                  if f["form_id"] == "snippet-review" and f["form_version"] == 3)
    validate_form(bugfix)
    validate_form(review)
    b = {p["phase"]: p["actor"] for p in bugfix["phases"]}
    r = {p["phase"]: p["actor"] for p in review["phases"]}
    assert b["intake"] == "plane" and b["charter"] == "plane"
    assert b["impl"] == "worker"
    assert r["charter"] == "plane"
    assert r["fix-handling"] == "worker"
    assert all(p["step_id"].startswith("bugfix-v3-") for p in bugfix["phases"])
    assert all(p["step_id"].startswith("snippet-review-v3-")
               for p in review["phases"])


@requires_db
def test_worker_cannot_claim_bugfix_intake_plane_submits(engine) -> None:
    task_id = PREFIX + "bugfix"
    create_task(engine, "bugfix", "v3 guard", PROJECT, task_id=task_id)
    plane = declare_role(engine, "plane", pid=988001, harness="test",
                         project_id=PROJECT)["agent_id"]
    worker = declare_role(engine, "worker", pid=988002, harness="test",
                          task_id=task_id)["agent_id"]
    with pytest.raises(ValueError, match="plane-owned"):
        claim(engine, task_id, "intake", ["impl"], "worker intake",
              agent_id=worker)
    out = submit_artifact(engine, task_id, "intake.md",
                          content_ref="# Intake\nbug report + context",
                          agent_id=plane)
    assert out["phase"] == "intake"


@requires_db
def test_worker_cannot_claim_review_charter_plane_submits(engine) -> None:
    task_id = PREFIX + "review"
    create_task(engine, "snippet-review", "v3 guard", PROJECT, task_id=task_id)
    plane = declare_role(engine, "plane", pid=988003, harness="test",
                         project_id=PROJECT)["agent_id"]
    worker = declare_role(engine, "worker", pid=988004, harness="test",
                          task_id=task_id)["agent_id"]
    with pytest.raises(ValueError, match="plane-owned"):
        claim(engine, task_id, "charter", ["impl"], "worker charter",
              agent_id=worker)
    out = submit_artifact(engine, task_id, "brief-review.md",
                          content_ref="# Brief\nprovided scope + question",
                          agent_id=plane)
    assert out["phase"] == "charter"
