"""Rounds B+C tests (2026-12-23): claim-change + gate-release signals,
tick templates, review-slot visibility, unknown-param refusal,
TOOL_EXAMPLES schema validation, declare_role boot block, template
budget warn, migration 0036 idempotent up/down.

Needs a live Postgres (scratch DB) for the DB tests; skipped when
unreachable.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from workflow_app import __version__
from workflow_app.config import Config, load_config
from workflow_app.db import connect, now_epoch
from workflow_app.health import status
from workflow_app.human import fill_decision, release_decision
from workflow_app.mcp_server import (
    TOOL_EXAMPLES,
    build_server,
    validate_tool_example,
)
from workflow_app.plane import create_task, ratify, request_review, transition
from workflow_app.roles import boot_state, declare_role
from workflow_app.selftest import TEMPLATE_BUDGET_CHARS, template_budget_report
from workflow_app.worker import claim, record_review

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-bc-project"
PREFIX = "test-bc-"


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
        eng.execute(f"DELETE FROM {table} WHERE task_id LIKE '{PREFIX}%'")
    eng.execute(f"DELETE FROM agents WHERE task_id LIKE '{PREFIX}%'")
    eng.execute("DELETE FROM agents WHERE agent_id LIKE 'claude:996%'")
    eng.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    eng.close()


def _task(engine, task_id: str, phase: str = "impl") -> str:
    create_task(engine, "feature", f"test {task_id}", PROJECT, task_id=task_id)
    engine.execute("UPDATE tasks SET phase = %s, status = 'IN_PROGRESS' "
                   "WHERE task_id = %s", (phase, task_id))
    return task_id


def _agent(engine, role: str, pid: int, task_id: str | None = None,
           project_id: str | None = None) -> str:
    row = declare_role(engine, role, pid=pid, harness="claude",
                       task_id=task_id, project_id=project_id)
    return row["agent_id"]


def _notices(engine, task_id: str, notice_type: str) -> list[dict]:
    rows = engine.fetchall(
        """SELECT recipient_role, body FROM notices
           WHERE task_id = %s AND notice_type = %s ORDER BY notice_id""",
        (task_id, notice_type))
    return [{"recipient_role": r["recipient_role"],
             "body": json.loads(r["body"])} for r in rows]


# --- B5: claim-change notices ------------------------------------------------

@requires_db
def test_claim_grant_and_token_change_notices_to_plane(engine) -> None:
    task_id = _task(engine, PREFIX + "grant")
    worker = _agent(engine, "worker", 996001, task_id)
    first = claim(engine, task_id, "impl", ["src/a/"], "impl work",
                  agent_id=worker)
    assert first["granted"]
    grants = [n for n in _notices(engine, task_id, "claim_change")
              if n["body"]["event"] == "grant"]
    assert len(grants) == 1
    assert grants[0]["recipient_role"] == "plane"
    assert grants[0]["body"]["claim_id"] == first["claim_id"]
    assert grants[0]["body"]["resource_tokens"] == ["src/a/"]
    # No token_change on the first claim (no previous tokens).
    assert not [n for n in _notices(engine, task_id, "claim_change")
                if n["body"]["event"] == "token_change"]
    # Release the first claim, re-claim with different tokens.
    engine.execute("UPDATE claims SET status = 'RELEASED' WHERE claim_id = %s",
                   (first["claim_id"],))
    second = claim(engine, task_id, "impl", ["src/b/"], "impl work again",
                   agent_id=worker)
    assert second["granted"]
    changes = [n for n in _notices(engine, task_id, "claim_change")
               if n["body"]["event"] == "token_change"]
    assert len(changes) == 1
    assert changes[0]["recipient_role"] == "plane"
    assert changes[0]["body"]["previous_resource_tokens"] == ["src/a/"]
    assert changes[0]["body"]["resource_tokens"] == ["src/b/"]


@requires_db
def test_claim_denied_notice_to_plane(engine) -> None:
    task_id = _task(engine, PREFIX + "denied")
    worker = _agent(engine, "worker", 996011, task_id)
    other = _agent(engine, "worker", 996012, task_id)
    assert claim(engine, task_id, "impl", ["src/"], "mine",
                 agent_id=worker)["granted"]
    denied = claim(engine, task_id, "impl", ["src/"], "also mine",
                   agent_id=other)
    assert not denied["granted"]
    rows = [n for n in _notices(engine, task_id, "claim_change")
            if n["body"]["event"] == "denied"]
    assert len(rows) == 1
    assert rows[0]["recipient_role"] == "plane"
    assert rows[0]["body"]["worker_id"] == other


@requires_db
def test_ratify_grant_and_revoke_notices_to_worker(engine) -> None:
    task_id = _task(engine, PREFIX + "ratify")
    worker = _agent(engine, "worker", 996021, task_id)
    # Ratify succeeds when prior-phase artifacts exist (brief-impl.md).
    engine.execute(
        """INSERT INTO artifacts (task_id, name, phase, kind, required,
                                  content_ref, created_at)
           VALUES (%s, 'brief-impl.md', 'charter', 'document', true,
                   '.history/x/brief-impl.md', %s)""",
        (task_id, now_epoch()))
    granted = claim(engine, task_id, "impl", ["src/"], "impl",
                    agent_id=worker)
    result = ratify(engine, granted["claim_id"])
    assert result["ratified"] is True, result["checks"]
    rows = [n for n in _notices(engine, task_id, "claim_change")
            if n["body"]["event"] == "grant"
            and n["body"]["status"] == "EXECUTING"]
    assert len(rows) == 1 and rows[0]["recipient_role"] == "worker"
    # Ratify refusal (claim phase no longer the task phase) => revoke.
    engine.execute("UPDATE claims SET status = 'RELEASED' WHERE claim_id = %s",
                   (granted["claim_id"],))
    stale_phase = claim(engine, task_id, "impl", ["src/"], "impl 2",
                        agent_id=worker)
    engine.execute("UPDATE tasks SET phase = 'fix' WHERE task_id = %s",
                   (task_id,))
    refused = ratify(engine, stale_phase["claim_id"])
    assert refused["ratified"] is False
    rows = [n for n in _notices(engine, task_id, "claim_change")
            if n["body"]["event"] == "revoke"]
    assert len(rows) == 1
    assert rows[0]["recipient_role"] == "worker"
    assert rows[0]["body"]["status"] == "DENIED"
    assert rows[0]["body"]["reason"]


@requires_db
def test_release_notice_to_worker_on_cancel(engine) -> None:
    task_id = _task(engine, PREFIX + "release")
    plane = _agent(engine, "plane", 996031, project_id=PROJECT)
    worker = _agent(engine, "worker", 996032, task_id)
    granted = claim(engine, task_id, "impl", ["src/"], "impl",
                    agent_id=worker)
    # Cancel is human-order only; the plane relays the verbatim order.
    with pytest.raises(ValueError, match="human-order only"):
        transition(engine, task_id, to_status="CANCEL",
                   evidence="human order", agent_id=plane)
    transition(engine, task_id, to_status="CANCEL",
               evidence="human order", agent_id=plane, human_order=True)
    # The human-order cancel releases holding claims directly and surfaces
    # a task_cancelled notice to the worker seat (no claim_change release
    # notice on this path in src).
    claim_row = engine.fetchone(
        "SELECT status FROM claims WHERE claim_id = %s",
        (granted["claim_id"],))
    assert claim_row["status"] == "RELEASED"
    rows = _notices(engine, task_id, "task_cancelled")
    assert len(rows) == 1
    assert rows[0]["recipient_role"] == "worker"
    assert rows[0]["body"]["task_id"] == task_id
    assert rows[0]["body"]["evidence"] == "human order"


@requires_db
def test_stale_takeover_revoke_notices(engine) -> None:
    task_id = _task(engine, PREFIX + "stale")
    dead = _agent(engine, "worker", 996041, task_id)
    live = _agent(engine, "worker", 996042, task_id)
    first = claim(engine, task_id, "impl", ["src/"], "impl", agent_id=dead)
    # Dead by both signals: heartbeat long ago, no worklog.
    engine.execute(
        "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
        (now_epoch() - 7200, dead))
    second = claim(engine, task_id, "impl", ["src/"], "takeover",
                   agent_id=live)
    assert second["granted"]
    rows = [n for n in _notices(engine, task_id, "claim_change")
            if n["body"]["event"] == "revoke"
            and n["body"]["claim_id"] == first["claim_id"]]
    assert {r["recipient_role"] for r in rows} == {"plane", "worker"}
    assert all(r["body"]["status"] == "STALE" for r in rows)


# --- B6: gate-release notice ---------------------------------------------------

@requires_db
def test_gate_release_notice_to_plane(engine) -> None:
    task_id = _task(engine, PREFIX + "gate", phase="charter")
    filled = fill_decision(engine, task_id, "charter-gate", "proceed")
    assert filled["status"] == "HELD"
    assert _notices(engine, task_id, "gate_released") == []
    release_decision(engine, filled["decision_id"])
    rows = _notices(engine, task_id, "gate_released")
    assert len(rows) == 1
    assert rows[0]["recipient_role"] == "plane"
    assert rows[0]["body"]["decision_id"] == filled["decision_id"]
    assert rows[0]["body"]["gate"] == "charter-gate"
    # fill+release in one step (board Submit) signals too.
    task2 = _task(engine, PREFIX + "gate2", phase="charter")
    fill_decision(engine, task2, "charter-gate", "proceed", release=True)
    assert len(_notices(engine, task2, "gate_released")) == 1


# --- B7/B8: tick templates, status heartbeat age, review visibility ----------

def test_tick_routine_templates() -> None:
    seeds = json.loads((APP_DIR / "seeds/agent_roles.json").read_text())
    templates = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    worker = templates["worker"]
    for clause in ("heartbeat(agent_id)",
                   "get_notices(recipient_role=worker",
                   "get_inbox(recipient_role=worker",
                   "get_task(task_id, agent_id)",
                   "CronList spot-check every tick",
                   "Orphan wake",
                   "claim_change"):
        assert clause in worker, clause
    plane = templates["plane"]
    for clause in ("heartbeat_age_seconds",
                   "never from transcript mtime",
                   "get_notices(recipient_role=plane",
                   "CronList spot-check every tick",
                   "Orphan wake",
                   "gate_released",
                   "review-subagent"):
        assert clause in plane, clause
    # No reviewer role/template: the plane template carries the
    # review-subagent dispatch + plane-called record_review instead.
    assert "reviewer" not in templates
    for clause in ("Review-subagent (no reviewer role)",
                   "record_review is plane-called",
                   "does not declare_role, claim, spawn as a workflow agent"):
        assert clause in plane, clause
    assert "never call record_review" in worker
    for role in ("plane", "worker"):
        assert "boot block" in templates[role], role
        assert "migration_ceiling" in templates[role], role


@requires_db
def test_status_carries_heartbeat_age(engine) -> None:
    task_id = _task(engine, PREFIX + "status")
    plane = _agent(engine, "plane", 996051, project_id=PROJECT)
    worker = _agent(engine, "worker", 996052, task_id)
    engine.execute(
        "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
        (now_epoch() - 600, worker))
    result = status(engine, plane)
    entry = next(a for a in result["agents"] if a["agent_id"] == worker)
    assert entry["role"] == "worker"
    assert 590 <= entry["heartbeat_age_seconds"] <= 620
    assert entry["last_heartbeat"] is not None


@requires_db
def test_review_slot_visibility(engine) -> None:
    task_id = _task(engine, PREFIX + "review")
    plane = _agent(engine, "plane", 996061, project_id=PROJECT)
    # Feature v2: the slot needs a diff anchor; the assignment notice
    # goes to the plane (its review-subagent has no seat/inbox).
    slot = request_review(engine, task_id, "code-review", agent_id=plane,
                          base_commit="aaa111", head_commit="bbb222",
                          step_id="feature-v2-07-code-review")
    assert slot["actor"] == "review-subagent"
    requested = _notices(engine, task_id, "review_subagent_assignment")
    assert requested[0]["recipient_role"] == "plane"
    assert requested[0]["body"]["review_id"] == slot["review_id"]
    assert requested[0]["body"]["actor"] == "review-subagent"
    assert requested[0]["body"]["base_commit"] == "aaa111"
    record_review(engine, slot["review_id"], "PASS",
                  [{"finding": "F1", "text": "note"}],
                  agent_id=plane, run_id="bc-run-1")
    recorded = _notices(engine, task_id, "review_recorded")
    by_role = {n["recipient_role"]: n["body"] for n in recorded}
    assert by_role["plane"]["recorder"] == plane
    assert by_role["plane"]["run_id"] == "bc-run-1"
    assert by_role["plane"]["review_id"] == slot["review_id"]
    # The worker sees the findings, authored by the review-subagent run.
    assert by_role["worker"]["findings"][0]["author"] == \
        "review-subagent:bc-run-1"


# --- C9/C10: unknown params + example validation -------------------------------

@requires_db
def test_unknown_param_refused_by_name_all_tools(engine) -> None:
    async def run() -> None:
        from mcp.client import Client

        server = build_server(Config(db_dsn=load_config().db_dsn))
        async with Client(server) as client:
            tools = await client.list_tools()
            assert len(tools.tools) == 37  # get_artifact added
            assert "pending_area" in {t.name for t in tools.tools}
            for tool in tools.tools:
                result = await client.call_tool(
                    tool.name, {"bogus_param_xyz": 1})
                assert result.is_error, tool.name
                text = result.content[0].text
                assert "bogus_param_xyz" in text, (tool.name, text)
                assert "unknown parameter" in text, (tool.name, text)
                assert "example:" in text, (tool.name, text)
            # A known-parameter call still runs.
            ok = await client.call_tool("health_check", {})
            assert not ok.is_error

    asyncio.run(run())


@requires_db
def test_tool_examples_validate_against_schemas(engine) -> None:
    async def run() -> None:
        from mcp.client import Client

        server = build_server(Config(db_dsn=load_config().db_dsn))
        async with Client(server) as client:
            tools = await client.list_tools()
            for tool in tools.tools:
                failures = validate_tool_example(
                    tool.name, TOOL_EXAMPLES[tool.name], tool.input_schema)
                assert failures == [], (tool.name, failures)

    asyncio.run(run())
    # The validator itself catches drift.
    schema = {"type": "object",
              "properties": {"task_id": {"type": "string"}},
              "required": ["task_id"]}
    assert validate_tool_example("get_task", "get_task(task_id='x')", schema) == []
    assert validate_tool_example("get_task", "get_task(bogus='x')", schema)
    assert validate_tool_example("get_task", "get_task(task_id=3)", schema)
    assert validate_tool_example("get_task", "get_task()", schema)
    assert validate_tool_example("get_task", "get_task(task_id=<x>)", schema)


# --- C11: boot block ------------------------------------------------------------

@requires_db
def test_declare_role_boot_block(engine) -> None:
    task_id = _task(engine, PREFIX + "boot")
    row = declare_role(engine, "worker", pid=996071, harness="claude",
                       task_id=task_id)
    boot = boot_state(engine, row)
    assert boot["version"] == __version__
    assert boot["role"] == "worker"
    assert boot["task_id"] == task_id
    assert boot["ladder"]["rung"] == "HOT"
    assert boot["ladder"]["cron"] == f"*/{boot['ladder']['minutes']} * * * *"
    assert set(boot["pending"]) == {"notices", "inbox", "held_decisions"}
    # Pending counts see a fresh claim_change notice for the plane seat.
    plane = declare_role(engine, "plane", pid=996072, harness="claude",
                         project_id=PROJECT)
    claim(engine, task_id, "impl", ["src/"], "impl",
          agent_id=row["agent_id"])
    plane_boot = boot_state(engine, plane)
    assert plane_boot["project_id"] == PROJECT
    assert plane_boot["pending"]["notices"] >= 1
    assert plane_boot["migration_ceiling"] is None or \
        plane_boot["migration_ceiling"].startswith("00")


@requires_db
def test_mcp_declare_role_carries_boot(engine) -> None:
    task_id = _task(engine, PREFIX + "mcpboot")

    async def run() -> dict:
        from mcp.client import Client

        server = build_server(Config(db_dsn=load_config().db_dsn))
        async with Client(server) as client:
            result = await client.call_tool("declare_role", {
                "role": "worker", "task_id": task_id, "pid": 996081,
                "harness": "claude"})
            assert not result.is_error, result.content
            return result.structured_content

    payload = asyncio.run(run())
    boot = payload["boot"]
    assert boot["version"] == __version__
    assert boot["task_id"] == task_id
    assert boot["ladder"]["rung"] == "HOT"


# --- C12: template budget --------------------------------------------------------

def test_template_budget_report_warns_not_refuses() -> None:
    report = template_budget_report(APP_DIR)
    assert set(report["roles"]) == set(TEMPLATE_BUDGET_CHARS)
    for role, entry in report["roles"].items():
        assert entry["chars"] > 0
        assert entry["budget"] == TEMPLATE_BUDGET_CHARS[role]
    assert report["warnings"] == []


# --- migration 0036 ---------------------------------------------------------------

@requires_db
def test_migration_0036_idempotent_up_down(engine) -> None:
    up = (APP_DIR / "migrations"
          / "0036_signals_tick_slim_templates.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0036_signals_tick_slim_templates.down.sql").read_text()
    seeds = json.loads((APP_DIR / "seeds/agent_roles.json").read_text())
    seed_templates = {r["name"]: r["template"] for r in seeds["agent_roles"]}

    def templates() -> dict[str, str]:
        return {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")}

    original = templates()
    try:
        # Normalise to the pre-0036 baseline first (the scratch DB may
        # already carry 0036), then up/down/up must round-trip exactly.
        engine.execute(down)
        baseline = templates()
        # Up twice: second run is a no-op.
        engine.execute(up)
        after_up = templates()
        engine.execute(up)
        assert templates() == after_up
        assert "reviewer" not in after_up
        for role in ("plane", "worker"):
            assert "CronList spot-check every tick" in after_up[role]
            assert "Orphan wake" in after_up[role]
        # Down twice: restores the original text, second run no-op.
        engine.execute(down)
        after_down = templates()
        engine.execute(down)
        assert templates() == after_down
        assert after_down == baseline
        # Up again lands on the same text (round-trip stable).
        engine.execute(up)
        assert templates() == after_up
        # Up from the pre-0036 baseline lands exactly on seed text.
        assert after_up["plane"] == seed_templates["plane"]
        assert after_up["worker"] == seed_templates["worker"]
        assert "reviewer" not in seed_templates
    finally:
        # Leave the DB as found.
        engine.execute(down)
        for name, template in original.items():
            engine.execute(
                "UPDATE agent_roles SET template = %s WHERE name = %s",
                (template, name))
