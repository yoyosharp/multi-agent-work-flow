"""Feature v4: intake + charter belong to the plane; the worker reads the
prepared requirements and starts at its own worker-actor phase."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.forms import validate_form
from workflow_app.human import fill_decision
from workflow_app.plane import create_task, spawn, transition
from workflow_app.roles import RoleError, declare_role
from workflow_app.worker import ask_qa, claim, submit_artifact

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-feature-v4-project"
PREFIX = "test-feature-v4-"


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
    eng.execute("DELETE FROM agents WHERE agent_id LIKE 'test:987%'")
    eng.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    eng.close()


def test_v4_form_assigns_intake_and_charter_to_plane() -> None:
    forms = json.loads((APP_DIR / "seeds" / "forms.json").read_text())["forms"]
    v4 = next(
        f for f in forms if f["form_id"] == "feature" and f["form_version"] == 4
    )
    validate_form(v4)
    actors = {p["phase"]: p["actor"] for p in v4["phases"]}
    assert actors["intake"] == "plane"
    assert actors["charter"] == "plane"
    assert actors["plan"] == "worker"
    assert all(p["step_id"].startswith("feature-v4-") for p in v4["phases"])


@requires_db
def test_worker_cannot_claim_plane_owned_intake_or_charter(engine) -> None:
    task_id = PREFIX + "claim"
    create_task(engine, "feature", "v4 claim guard", PROJECT, task_id=task_id)
    worker = declare_role(
        engine, "worker", pid=987001, harness="test", task_id=task_id
    )["agent_id"]
    with pytest.raises(ValueError, match="plane-owned"):
        claim(engine, task_id, "intake", ["impl"], "worker intake", agent_id=worker)
    engine.execute(
        "UPDATE tasks SET phase = 'charter' WHERE task_id = %s", (task_id,)
    )
    with pytest.raises(ValueError, match="plane-owned"):
        claim(engine, task_id, "charter", ["impl"], "worker charter", agent_id=worker)


@requires_db
def test_spawn_worker_refused_on_plane_owned_phase(engine) -> None:
    task_id = PREFIX + "spawn"
    create_task(engine, "feature", "v4 spawn guard", PROJECT, task_id=task_id)
    plane = declare_role(
        engine, "plane", pid=987002, harness="test", project_id=PROJECT
    )["agent_id"]
    for phase in ("intake", "charter"):
        with pytest.raises(RoleError, match="plane-owned"):
            spawn(engine, "worker", task_id, phase, agent_id=plane)
    engine.execute(
        "UPDATE tasks SET phase = 'impl' WHERE task_id = %s", (task_id,)
    )
    spawned = spawn(engine, "worker", task_id, "impl", agent_id=plane)
    assert spawned["spawned"] is True and spawned["phase"] == "impl"


@requires_db
def test_plane_prepares_intake_and_charter_then_worker_starts_at_plan(engine) -> None:
    task_id = PREFIX + "flow"
    create_task(engine, "feature", "v4 flow", PROJECT, task_id=task_id)
    plane = declare_role(
        engine, "plane", pid=987003, harness="test", project_id=PROJECT
    )["agent_id"]
    worker = declare_role(
        engine, "worker", pid=987004, harness="test", task_id=task_id
    )["agent_id"]

    with pytest.raises(ValueError, match="read the prepared requirements only"):
        submit_artifact(
            engine, task_id, "intake.md",
            content_ref="# Intake\nrequirement + context",
            agent_id=worker,
        )

    intake = submit_artifact(
        engine, task_id, "intake.md",
        content_ref="# Intake\nrequirement + context",
        agent_id=plane,
    )
    assert intake["phase"] == "intake"
    # Plane-owned requirement gathering asks the human directly: the
    # worker-first decisiveness gate does not apply here.
    qa = ask_qa(
        engine, task_id, "Which requirement wins on conflict?",
        agent_id=plane, slot_ref="Q1",
    )
    assert qa["status"] == "OPEN"

    fill_decision(
        engine, task_id, "charter-gate", "proceed",
        decided_by="human", release=True,
    )
    moved = transition(engine, task_id, "charter", agent_id=plane)
    assert moved["phase"] == "charter"

    brief = submit_artifact(
        engine, task_id, "brief-impl.md",
        content_ref="# Brief\nfull charter + prepared requirements",
        agent_id=plane,
    )
    assert brief["phase"] == "charter"
    moved = transition(engine, task_id, "plan", agent_id=plane)
    assert moved["phase"] == "plan" and moved["status"] == "IN_PROGRESS"

    claimed = claim(
        engine, task_id, "plan", ["impl"], "read prepared requirements",
        agent_id=worker,
    )
    assert claimed["granted"] is True
