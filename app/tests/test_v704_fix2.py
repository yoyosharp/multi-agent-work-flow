"""v7.0.4 fix round 2 tests: MCP error surfacing, wake registration,
claim contract + default tokens, importer artifact backfill, pid=0.

Needs a live Postgres for the DB tests; skipped when unreachable.
Scratch rows use the `test-fix2-` prefix and are deleted in finally
blocks.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.mcp_server import build_server
from workflow_app.roles import RoleError, declare_role, register_agent
from workflow_app.worker import claim, submit_artifact

PROJECT = "test-fix2-project"
APP_DIR = Path(__file__).resolve().parents[1]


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
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )
    yield eng
    eng.execute("DELETE FROM agents WHERE pid >= 778000 AND pid < 779000")
    eng.close()


def _insert_task(engine, task_id: str, phase: str = "charter",
                 status: str = "PLANNED", form_id: str = "feature") -> None:
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version,
                              status, phase, goal)
           VALUES (%s, %s, %s, 0, %s, %s, 'test task')
           ON CONFLICT (task_id) DO UPDATE SET phase = EXCLUDED.phase,
               status = EXCLUDED.status""",
        (task_id, PROJECT, form_id, status, phase),
    )


def _cleanup_task(engine, task_id: str) -> None:
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _worker(engine, pid: int, task_id: str) -> str:
    return declare_role(engine, "worker", task_id=task_id, pid=pid,
                        harness="test")["agent_id"]


# --- 1. MCP error surfacing -------------------------------------------------

@requires_db
def test_mcp_tool_errors_surface_message(engine) -> None:
    """Refusal reasons reach the MCP client (not bare 'Error executing')."""
    task_id = "test-fix2-mcp-1"
    _insert_task(engine, task_id)
    server = build_server()

    async def run() -> None:
        from mcp.client import Client

        async with Client(server) as client:
            # Worker-only tool called as plane (no agent_id).
            r = await client.call_tool(
                "submit_artifact",
                {"task_id": task_id, "name": "brief-impl.md",
                 "content_ref": "/tmp/brief.md"},
            )
            assert r.is_error
            text = " ".join(c.text for c in r.content)
            assert "worker" in text, text
            assert text.strip() != "Error executing tool submit_artifact"

            # Claim without agent_id: role refusal text surfaces.
            r = await client.call_tool(
                "claim",
                {"task_id": task_id, "phase": "charter",
                 "resource_tokens": ["src/"], "reason": "evidence"},
            )
            assert r.is_error
            text = " ".join(c.text for c in r.content)
            assert "may not call this tool" in text, text

            # Unknown task: its message surfaces.
            r = await client.call_tool(
                "get_task", {"task_id": "test-fix2-no-such-task"})
            assert r.is_error
            text = " ".join(c.text for c in r.content)
            assert "test-fix2-no-such-task" in text, text

            # Resource errors surface too.
            with pytest.raises(Exception) as excinfo:
                await client.read_resource("workflow://instructions/nope")
            assert "no such role" in str(excinfo.value)

    try:
        asyncio.run(run())
    finally:
        _cleanup_task(engine, task_id)


@requires_db
def test_mcp_claim_wrong_phase_message_surfaces(engine) -> None:
    task_id = "test-fix2-mcp-2"
    _insert_task(engine, task_id, phase="charter")
    worker_id = _worker(engine, 778001, task_id)
    server = build_server()

    async def run() -> None:
        from mcp.client import Client

        async with Client(server) as client:
            r = await client.call_tool(
                "claim",
                {"task_id": task_id, "phase": "impl",
                 "resource_tokens": ["src/"], "reason": "evidence",
                 "agent_id": worker_id},
            )
            assert r.is_error
            text = " ".join(c.text for c in r.content)
            assert "charter" in text and "impl" in text, text

    try:
        asyncio.run(run())
    finally:
        _cleanup_task(engine, task_id)


# --- 2. wake registration text ----------------------------------------------

def test_boot_commands_carry_wake_registration() -> None:
    plane = (APP_DIR / "bootstrap/commands/control-plane.md").read_text()
    assert "CronCreate" in plane and "CronList" in plane
    assert "wake" in plane.lower()
    worker = (APP_DIR / "bootstrap/commands/worker.md").read_text()
    assert "CronCreate" in worker and "CronList" in worker
    # Claim contract in the worker boot command.
    assert "agent_id" in worker and "resource_tokens" in worker


@requires_db
def test_role_templates_carry_wake_and_claim_contract(engine) -> None:
    plane = engine.fetchone(
        "SELECT template FROM agent_roles WHERE name = 'plane'")["template"]
    assert "CronCreate" in plane and "CronList" in plane
    worker = engine.fetchone(
        "SELECT template FROM agent_roles WHERE name = 'worker'")["template"]
    assert "CronCreate" in worker
    assert "Claim contract" in worker
    # Seeds match the DB templates (fresh install == migrated install).
    seeds = json.loads((APP_DIR / "seeds/agent_roles.json").read_text())
    by_name = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    assert by_name["plane"] == plane
    assert by_name["worker"] == worker


# --- 3. claim default tokens --------------------------------------------------

@requires_db
def test_claim_defaults_resource_tokens(engine) -> None:
    task_id = "test-fix2-claim-1"
    _insert_task(engine, task_id)
    worker_id = _worker(engine, 778002, task_id)
    try:
        result = claim(engine, task_id, "charter", None, "evidence",
                       agent_id=worker_id)
        assert result["granted"] is True
        assert result["resource_tokens"] == [f"task:{task_id}"]
        assert result["resource_tokens_defaulted"] is True
    finally:
        _cleanup_task(engine, task_id)


@requires_db
def test_claim_explicit_tokens_preserved(engine) -> None:
    task_id = "test-fix2-claim-2"
    _insert_task(engine, task_id)
    worker_id = _worker(engine, 778003, task_id)
    try:
        result = claim(engine, task_id, "charter", ["src/feature/"],
                       "evidence", agent_id=worker_id)
        assert result["granted"] is True
        assert result["resource_tokens"] == ["src/feature/"]
        assert result["resource_tokens_defaulted"] is False
    finally:
        _cleanup_task(engine, task_id)


# --- 4. importer artifact backfill --------------------------------------------

@requires_db
def test_backfill_missing_earlier_phase_artifact(engine) -> None:
    """Imported task resumed at unit-test, impl-commits missing (commit
    lists are not imported): the current-phase claim holder backfills."""
    task_id = "test-fix2-backfill-1"
    _insert_task(engine, task_id, phase="unit-test", status="IN_PROGRESS")
    worker_id = _worker(engine, 778004, task_id)
    try:
        granted = claim(engine, task_id, "unit-test", ["src/"], "resume",
                        agent_id=worker_id)
        assert granted["granted"] is True
        row = submit_artifact(
            engine, task_id, "impl-commits",
            content_ref=json.dumps(["abc1234"]), agent_id=worker_id)
        assert row["name"] == "impl-commits"
        audit = engine.fetchone(
            """SELECT action FROM audit_trail
               WHERE entity = 'artifact' AND entity_id = %s
               ORDER BY audit_id DESC LIMIT 1""",
            (str(row["artifact_id"]),),
        )
        assert audit["action"] == "backfill:impl-commits"
        # Now it exists: overwriting via backfill is refused.
        with pytest.raises(ValueError, match="no holding claim"):
            submit_artifact(
                engine, task_id, "impl-commits",
                content_ref=json.dumps(["def5678"]), agent_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)


@requires_db
def test_backfill_refused_without_current_claim(engine) -> None:
    task_id = "test-fix2-backfill-2"
    _insert_task(engine, task_id, phase="unit-test", status="IN_PROGRESS")
    worker_id = _worker(engine, 778005, task_id)
    try:
        with pytest.raises(ValueError, match="no holding claim"):
            submit_artifact(
                engine, task_id, "impl-commits",
                content_ref=json.dumps(["abc1234"]), agent_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)


# --- 5. pid=0 phantom -----------------------------------------------------------

@requires_db
def test_declare_role_rejects_pid_zero(engine) -> None:
    with pytest.raises(RoleError, match="pid 0"):
        declare_role(engine, "worker", task_id=None, pid=0, harness="claude")
    with pytest.raises(RoleError, match="pid -1"):
        declare_role(engine, "plane", pid=-1, harness="claude")
    row = engine.fetchone(
        "SELECT 1 AS ok FROM agents WHERE agent_id LIKE 'claude:0%'")
    assert row is None


@requires_db
def test_register_agent_rejects_pid_zero(engine) -> None:
    with pytest.raises(RoleError, match="pid 0"):
        register_agent(engine, pid=0, harness="claude", role="worker")
    row = engine.fetchone(
        "SELECT 1 AS ok FROM agents WHERE pid = 0")
    assert row is None
