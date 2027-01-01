"""v7.0.6 fix9: plane spawns a worker only on explicit human order.

2027-01-01 ruling: "plane only spawns worker by order (later may be
config)". Handoff != spawn: a missing/dead target worker or a worker
phase waiting is not authorization; no live worker => surface to the
human and wait, live owner => route it. Worker never spawns anyone.
Review stays harness review-subagent, helper human-bound. The DB
cannot verify a chat order, so enforcement is instruction + tool
description; no self-asserted order flag (fake security). Human
board/CLI spawn is unchanged.
"""
import json
from pathlib import Path

from workflow_app.selftest import template_budget_report

APP_DIR = Path(__file__).resolve().parent.parent


def _templates():
    data = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    return {r["name"]: r["template"] for r in data["agent_roles"]}


def test_plane_spawn_by_human_order_only():
    plane = _templates()["plane"]
    assert "Spawn by order only: handoff != spawn." in plane
    assert "only on explicit human order" in plane
    assert "is NOT authorization" in plane
    assert "surface to human, wait" in plane
    assert "Live worker owns task => route it, never spawn" in plane
    assert "Review = harness review-subagent, never workflow spawn()" \
        in plane
    assert "helper human-bound only" in plane
    assert "never spawn them" in plane
    assert "spawn only human-ordered, at current claimable phase" in plane
    # Old autonomous-spawn implication gone.
    assert "spawn only at current claimable phase, else route live" \
        not in plane


def test_worker_never_spawns():
    worker = _templates()["worker"]
    assert "never spawn anyone" in worker
    assert "handoff via submit/inbox/WAITING" in worker
    assert "human orders any spawn" in worker


def test_spawn_tool_description_and_docstring_aligned():
    mcp = (APP_DIR / "src" / "workflow_app" / "mcp_server.py").read_text()
    assert "HUMAN ORDER ONLY" in mcp
    assert "handoff is not spawn" in mcp
    assert "spawn is the remedy" not in mcp
    plane_py = (APP_DIR / "src" / "workflow_app" / "plane.py").read_text()
    assert "only on explicit human order" in plane_py
    assert "fake security" in plane_py
    assert "spawn is the remedy" not in plane_py


def test_migration_0057_and_budgets():
    up = (APP_DIR / "migrations"
          / "0057_spawn_by_human_order_templates.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0057_spawn_by_human_order_templates.down.sql").read_text()
    assert "Spawn by order only" in up
    assert "never spawn anyone" in up
    assert "Spawn by order only" in down
    assert "No-fix-worker: you never spawn" in down
    assert template_budget_report(APP_DIR)["warnings"] == []
