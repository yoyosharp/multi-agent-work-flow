"""ack_notice tests (2026-12-21 notice/wake-gate fix).

get_notices was read-only and only spawn notices were ever consumed,
so review_recorded / review_requested / migration diff notices stayed
pending forever and every wake passed the wake-gate. ack_notice mirrors
ack_decision: addressed role only, single + bulk by notice_type/before,
spawn refused/excluded.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.roles import declare_role
from workflow_app.tools import get_notices
from workflow_app.worker import ack_notice

PROJECT = "test-notice-ack-project"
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


def _insert_task(engine, task_id: str) -> None:
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version,
                              status, phase, goal, last_action_at)
           VALUES (%s, %s, 'feature', 0, 'PLANNED', 'charter', 'goal', %s)
           ON CONFLICT (task_id) DO NOTHING""",
        (task_id, PROJECT, now_epoch()),
    )


def _cleanup(engine, task_id: str) -> None:
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM notices WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _agent(engine, role: str, pid: int, task_id: str | None = None) -> str:
    row = declare_role(engine, role, task_id=task_id, pid=pid,
                       harness="claude", project_id=PROJECT)
    return row["agent_id"]


def _notice(engine, task_id, recipient, notice_type, created_at=None) -> int:
    row = engine.fetchone(
        """INSERT INTO notices (task_id, recipient_role, notice_type, body,
                                is_pending, created_at)
           VALUES (%s, %s, %s, '{}', true, %s) RETURNING notice_id""",
        (task_id, recipient, notice_type, created_at or now_epoch()),
    )
    return row["notice_id"]


def _pending(engine, notice_id: int) -> bool:
    row = engine.fetchone(
        "SELECT is_pending FROM notices WHERE notice_id = %s", (notice_id,))
    return bool(row["is_pending"])


@requires_db
def test_single_ack_and_refusals(engine):
    task_id = "test-notice-ack-single"
    try:
        _insert_task(engine, task_id)
        plane_id = _agent(engine, "plane", 99501)
        worker_id = _agent(engine, "worker", 99502, task_id)
        nid = _notice(engine, task_id, "plane", "review_recorded")
        spawn_id = _notice(engine, task_id, "worker", "spawn")
        # Wrong role refused.
        with pytest.raises(ValueError, match="only the addressed role"):
            ack_notice(engine, notice_id=nid, agent_id=worker_id)
        # Spawn refused even for the addressed role.
        with pytest.raises(ValueError, match="spawn notice"):
            ack_notice(engine, notice_id=spawn_id, agent_id=worker_id)
        with pytest.raises(ValueError, match="no such notice"):
            ack_notice(engine, notice_id=999999999, agent_id=plane_id)
        # Single ack leaves pending; second ack refused.
        out = ack_notice(engine, notice_id=nid, agent_id=plane_id)
        assert out == {"acked": 1, "notice_ids": [nid],
                       "recipient_role": "plane"}
        assert not _pending(engine, nid)
        assert nid not in [r["notice_id"] for r in
                           get_notices(engine, recipient_role="plane")]
        with pytest.raises(ValueError, match="already acked"):
            ack_notice(engine, notice_id=nid, agent_id=plane_id)
        # Mixing single + bulk refused; unfiltered bulk refused.
        with pytest.raises(ValueError, match="not both"):
            ack_notice(engine, notice_id=nid, notice_type="diff",
                       agent_id=plane_id)
        with pytest.raises(ValueError, match="needs notice_type"):
            ack_notice(engine, agent_id=plane_id)
    finally:
        _cleanup(engine, task_id)


@requires_db
def test_bulk_by_type_and_before_excludes_spawn_and_other_role(engine):
    task_id = "test-notice-ack-bulk"
    try:
        _insert_task(engine, task_id)
        plane_id = _agent(engine, "plane", 99503)
        old = now_epoch() - 86400
        diff1 = _notice(engine, task_id, "plane", "diff", old)
        diff2 = _notice(engine, task_id, "plane", "diff", old)
        fresh = _notice(engine, task_id, "plane", "review_recorded")
        worker_diff = _notice(engine, task_id, "worker", "diff", old)
        spawn_id = _notice(engine, task_id, "plane", "spawn", old)
        # Bulk by type: plane's diffs only.
        out = ack_notice(engine, notice_type="diff", agent_id=plane_id)
        assert out["acked"] == 2
        assert set(out["notice_ids"]) == {diff1, diff2}
        assert _pending(engine, worker_diff)
        assert _pending(engine, fresh)
        # Bulk spawn type refused.
        with pytest.raises(ValueError, match="spawn"):
            ack_notice(engine, notice_type="spawn", agent_id=plane_id)
        # Bulk by before: old rows only, spawn excluded even when old.
        out = ack_notice(engine, before="2999-01-01T00:00:00Z",
                         agent_id=plane_id)
        assert fresh in out["notice_ids"]
        assert spawn_id not in out["notice_ids"]
        assert _pending(engine, spawn_id)
        assert not _pending(engine, fresh)
    finally:
        _cleanup(engine, task_id)


def test_notice_discipline_in_seeds_and_migration():
    seeds = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    templates = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    for role in ("plane", "worker"):
        assert "Inbox/notices: pending-only reads" in templates[role]
        assert "spawn notices never acked" in templates[role]
    up = (APP_DIR / "migrations" / "0026_notice_ack_templates.up.sql").read_text()
    down = (APP_DIR / "migrations" / "0026_notice_ack_templates.down.sql").read_text()
    assert up.count("Notice discipline") == 2
    assert down.count("Notice discipline") == 2  # the 2 removal strings


@requires_db
def test_mcp_tool_count_37_and_ack_notice_description(engine):
    from workflow_app.mcp_server import build_server

    server = build_server()

    async def run() -> None:
        from mcp.client import Client

        async with Client(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert len(tools) == 37
            assert "pending_area" in tools
            assert "ack_notice" in tools
            assert "wake-gate" in (tools["ack_notice"].description or "")
            props = tools["ack_notice"].input_schema["properties"]
            assert {"notice_id", "notice_type", "before", "agent_id"} <= set(props)

    asyncio.run(run())
