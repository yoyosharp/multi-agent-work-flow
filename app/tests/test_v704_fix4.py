"""v7.0.4 fix round 4 tests: generalised inbox ack, get_inbox pending
default + status filter, list body truncation + detail fetch
(day report §3b.1 — get_inbox re-served CONSUMED history; plane rows
could never be consumed).

Needs a live Postgres for the DB tests; skipped when unreachable.
Scratch rows use the `test-fix4-` prefix and are deleted in finally
blocks.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.human import fill_decision, release_decision
from workflow_app.roles import declare_role
from workflow_app.tools import get_inbox, get_notices
from workflow_app.wake import wake_needed
from workflow_app.worker import ack_decision, send_inbox

PROJECT = "test-fix4-project"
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
    eng.close()


def _insert_task(engine, task_id: str, status: str = "PLANNED") -> None:
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version,
                              status, phase, goal, last_action_at)
           VALUES (%s, %s, 'feature', 0, %s, 'charter', 'fix4 goal', %s)
           ON CONFLICT (task_id) DO UPDATE SET status = EXCLUDED.status""",
        (task_id, PROJECT, status, now_epoch()),
    )


def _cleanup(engine, task_id: str) -> None:
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    for table in ("claims", "decisions", "reviews", "worklog", "artifacts",
                  "qa", "inbox", "notices"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _agent(engine, role: str, pid: int, task_id: str | None = None) -> str:
    row = declare_role(engine, role, task_id=task_id, pid=pid,
                       harness="claude", project_id=PROJECT)
    return row["agent_id"]


def _insert_inbox(engine, task_id, recipient, status, body=None,
                  message_type="escalation") -> int:
    row = engine.fetchone(
        """INSERT INTO inbox (task_id, sender, recipient_role, message_type,
                              body, status, created_at)
           VALUES (%s, 'test-fix4', %s, %s, %s, %s, %s)
           RETURNING inbox_id""",
        (task_id, recipient, message_type,
         json.dumps(body or {"note": "x"}), status, now_epoch()),
    )
    return row["inbox_id"]


# --- 1. generalised ack ------------------------------------------------------


@requires_db
def test_plane_acks_own_held_escalation(engine):
    task_id = "test-fix4-plane-ack"
    plane_id = worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _agent(engine, "worker", 99401, task_id)
        plane_id = _agent(engine, "plane", 99402)
        sent = send_inbox(engine, task_id, "plane", "escalation",
                          {"blocked": "claim refused"}, agent_id=worker_id)
        assert sent["status"] == "HELD"
        # Pending by default, and it wakes the plane.
        pending = [r for r in get_inbox(engine, recipient_role="plane")
                   if r["task_id"] == task_id]
        assert [r["inbox_id"] for r in pending] == [sent["inbox_id"]]
        assert wake_needed(engine, "plane")["needed"]
        # Plain row: plane acks directly from HELD.
        acked = ack_decision(engine, sent["inbox_id"], agent_id=plane_id)
        assert acked["status"] == "CONSUMED"
        # Gone from pending; still there as opt-in history.
        assert [r for r in get_inbox(engine, recipient_role="plane")
                if r["task_id"] == task_id] == []
        history = [r for r in get_inbox(engine, recipient_role="plane",
                                         status="CONSUMED")
                   if r["task_id"] == task_id]
        assert [r["inbox_id"] for r in history] == [sent["inbox_id"]]
        with pytest.raises(ValueError, match="already CONSUMED"):
            ack_decision(engine, sent["inbox_id"], agent_id=plane_id)
    finally:
        _cleanup(engine, task_id)
        for agent_id in (plane_id, worker_id):
            if agent_id:
                engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))


@requires_db
def test_cross_role_ack_refused(engine):
    task_id = "test-fix4-cross-ack"
    plane_id = worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _agent(engine, "worker", 99403, task_id)
        plane_id = _agent(engine, "plane", 99404)
        to_plane = _insert_inbox(engine, task_id, "plane", "HELD")
        to_worker = _insert_inbox(engine, task_id, "worker", "RELEASED")
        with pytest.raises(ValueError, match="addressed to 'plane'.*only the addressed role"):
            ack_decision(engine, to_plane, agent_id=worker_id)
        with pytest.raises(ValueError, match="addressed to 'worker'.*only the addressed role"):
            ack_decision(engine, to_worker, agent_id=plane_id)
        # Neither row moved.
        rows = get_inbox(engine, status="ALL")
        mine = {r["inbox_id"]: r["status"] for r in rows if r["task_id"] == task_id}
        assert mine == {to_plane: "HELD", to_worker: "RELEASED"}
    finally:
        _cleanup(engine, task_id)
        for agent_id in (plane_id, worker_id):
            if agent_id:
                engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))


@requires_db
def test_worker_decision_flow_unchanged(engine):
    task_id = "test-fix4-decision-ack"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _agent(engine, "worker", 99405, task_id)
        filled = fill_decision(engine, task_id, "charter-gate", "proceed")
        inbox = engine.fetchone(
            "SELECT inbox_id, status FROM inbox WHERE task_id = %s "
            "AND message_type = 'gate_decision'", (task_id,))
        assert inbox["status"] == "HELD"
        # HELD decision entry: ack refused until the human releases it.
        with pytest.raises(ValueError, match="HELD, not RELEASED"):
            ack_decision(engine, inbox["inbox_id"], agent_id=worker_id)
        release_decision(engine, filled["decision_id"])
        acked = ack_decision(engine, inbox["inbox_id"], agent_id=worker_id)
        assert acked["status"] == "CONSUMED"
        decision = engine.fetchone(
            "SELECT status FROM decisions WHERE decision_id = %s",
            (filled["decision_id"],))
        assert decision["status"] == "CONSUMED"
    finally:
        _cleanup(engine, task_id)
        if worker_id:
            engine.execute("DELETE FROM agents WHERE agent_id = %s", (worker_id,))


@requires_db
def test_plain_ack_on_parked_task_allowed_without_resume(engine):
    task_id = "test-fix4-parked-ack"
    plane_id = None
    try:
        _insert_task(engine, task_id, status="ON_STALE")
        plane_id = _agent(engine, "plane", 99406)
        inbox_id = _insert_inbox(engine, task_id, "plane", "HELD")
        acked = ack_decision(engine, inbox_id, agent_id=plane_id)
        assert acked["status"] == "CONSUMED"
        # Ack is inbox hygiene, not a human touch: still parked.
        task = engine.fetchone(
            "SELECT status FROM tasks WHERE task_id = %s", (task_id,))
        assert task["status"] == "ON_STALE"
    finally:
        _cleanup(engine, task_id)
        if plane_id:
            engine.execute("DELETE FROM agents WHERE agent_id = %s", (plane_id,))


# --- 2. status filter --------------------------------------------------------


@requires_db
def test_get_inbox_default_pending_and_status_opt_ins(engine):
    task_id = "test-fix4-status"
    try:
        _insert_task(engine, task_id)
        held = _insert_inbox(engine, task_id, "plane", "HELD")
        released = _insert_inbox(engine, task_id, "plane", "RELEASED")
        consumed = _insert_inbox(engine, task_id, "plane", "CONSUMED")

        def mine(rows):
            return [r["inbox_id"] for r in rows if r["task_id"] == task_id]

        assert mine(get_inbox(engine, recipient_role="plane")) == [held, released]
        assert mine(get_inbox(engine, recipient_role="plane",
                              status="PENDING")) == [held, released]
        assert mine(get_inbox(engine, recipient_role="plane",
                              status="HELD")) == [held]
        assert mine(get_inbox(engine, recipient_role="plane",
                              status="CONSUMED")) == [consumed]
        assert mine(get_inbox(engine, recipient_role="plane",
                              status="ALL")) == [held, released, consumed]
        with pytest.raises(ValueError, match="unknown inbox status"):
            get_inbox(engine, status="ARCHIVED")
    finally:
        _cleanup(engine, task_id)


# --- 3. truncation + detail --------------------------------------------------


@requires_db
def test_list_body_truncation_and_detail_fetch(engine):
    task_id = "test-fix4-truncation"
    try:
        _insert_task(engine, task_id)
        big = {"finding": "x" * 2000, "gate": "plan-approval"}
        big_id = _insert_inbox(engine, task_id, "plane", "HELD", body=big)
        small_id = _insert_inbox(engine, task_id, "plane", "HELD",
                                 body={"note": "short"})
        rows = {r["inbox_id"]: r for r in get_inbox(engine, recipient_role="plane")
                if r["task_id"] == task_id}
        big_row = rows[big_id]
        assert big_row["body"] is None
        assert big_row["body_truncated"] is True
        assert len(big_row["body_preview"]) == 200
        assert big_row["body_bytes"] >= 2000
        small_row = rows[small_id]
        assert small_row["body"] == {"note": "short"}
        assert small_row["body_truncated"] is False
        # Detail fetch: full body, one row.
        detail = get_inbox(engine, inbox_id=big_id)
        assert len(detail) == 1
        assert detail[0]["body"] == big
        assert detail[0]["body_truncated"] is False
        with pytest.raises(ValueError, match="no such inbox entry"):
            get_inbox(engine, inbox_id=999999999)
        # Notices: same preview contract + detail fetch.
        notice = engine.fetchone(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body,
                                    is_pending, created_at)
               VALUES (%s, 'plane', 'review_recorded', %s, true, %s)
               RETURNING notice_id""",
            (task_id, json.dumps(big), now_epoch()))
        listed = [r for r in get_notices(engine, recipient_role="plane")
                  if r["notice_id"] == notice["notice_id"]]
        assert listed[0]["body"] is None and listed[0]["body_truncated"] is True
        detail = get_notices(engine, notice_id=notice["notice_id"])
        assert detail[0]["body"] == big
    finally:
        _cleanup(engine, task_id)


# --- templates + tool surface ------------------------------------------------


def test_inbox_discipline_in_seeds_and_migration():
    seeds = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    templates = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    for role in ("plane", "worker"):
        assert "Inbox/notices: pending-only reads" in templates[role]
        assert "ack what you acted on" in templates[role].lower()
        assert f"recipient_role={role}" in templates[role]
    up = (APP_DIR / "migrations" / "0019_inbox_ack_templates.up.sql").read_text()
    down = (APP_DIR / "migrations" / "0019_inbox_ack_templates.down.sql").read_text()
    assert up.count("Inbox discipline") == 2
    assert "Inbox discipline" not in down


@requires_db
def test_mcp_tool_count_37_and_descriptions(engine):  # get_artifact added (36 -> 37)
    from workflow_app.mcp_server import build_server

    server = build_server()

    async def run() -> None:
        from mcp.client import Client

        async with Client(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert len(tools) == 37
            assert "pending_area" in tools
            assert "PENDING by default" in (tools["get_inbox"].description or "")
            assert "addressed to your role" in (tools["ack_decision"].description or "")
            props = tools["get_inbox"].input_schema["properties"]
            assert "status" in props and "inbox_id" in props

    asyncio.run(run())
