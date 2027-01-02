"""Phase 2 tests: MCP server + read tools + role loading.

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 2 is only verified when they run.

Scratch rows use task/agent ids prefixed `test-phase2-` and are deleted in
finally blocks, so the dev DB is left clean.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from workflow_app.assembly import compose_assembled_instruction
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.mcp_server import build_server
from workflow_app.roles import (
    RoleError,
    declare_role,
    register_agent,
    require_role,
)
from workflow_app.tools import (
    get_form,
    get_inbox,
    get_notices,
    get_task,
    list_forms,
    list_tasks,
)

APP_DIR = Path(__file__).resolve().parent.parent

PROJECT = "national-asset-income-db"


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
    """The project row comes from install, not from the seeds — and Phase 1's
    rollback test drops and re-creates the schema, which wipes it. Make sure
    it exists before a test inserts tasks."""
    engine.execute(
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )


def _insert_task(engine, task_id: str, form_id: str = "bugfix", status: str = "PLANNED",
                 phase: str = "charter", goal: str = "test task") -> None:
    _ensure_project(engine)
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version, status, phase, goal)
           VALUES (%s, %s, %s, 0, %s, %s, %s)""",
        (task_id, PROJECT, form_id, status, phase, goal),
    )


def _delete_task(engine, task_id: str) -> None:
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


@requires_db
def test_list_tasks_filters_and_cursor() -> None:
    engine = connect(load_config().db_dsn)
    ids = ["test-phase2-a", "test-phase2-b", "test-phase2-c"]
    try:
        _insert_task(engine, ids[0], form_id="bugfix", status="PLANNED")
        _insert_task(engine, ids[1], form_id="feature", status="IN_PROGRESS", phase="impl")
        _insert_task(engine, ids[2], form_id="bugfix", status="DONE", phase="done")
        all_rows = list_tasks(engine, project_id=PROJECT)
        got = [row["task_id"] for row in all_rows]
        assert ids == [t for t in got if t.startswith("test-phase2-")]
        planned = list_tasks(engine, status="PLANNED", project_id=PROJECT)
        assert [row["task_id"] for row in planned] == [ids[0]]
        features = list_tasks(engine, form_id="feature", project_id=PROJECT)
        assert [row["task_id"] for row in features] == [ids[1]]
        page1 = list_tasks(engine, project_id=PROJECT, limit=2)
        assert [row["task_id"] for row in page1] == ids[:2]
        page2 = list_tasks(engine, project_id=PROJECT, after_id=ids[1])
        assert [row["task_id"] for row in page2] == [ids[2]]
        assert list_tasks(engine, status="NOPE", project_id=PROJECT) == []
    finally:
        for task_id in ids:
            _delete_task(engine, task_id)
        engine.close()


@requires_db
def test_get_task_returns_form_claim_decisions() -> None:
    engine = connect(load_config().db_dsn)
    task_id = "test-phase2-detail"
    try:
        _insert_task(engine, task_id, form_id="bugfix", status="IN_PROGRESS", phase="impl")
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status)
               VALUES (%s, 'worker-1', 'impl', '["impl"]', 'EXECUTING')""",
            (task_id,),
        )
        engine.execute(
            """INSERT INTO decisions (task_id, gate, verdict, decided_by)
               VALUES (%s, 'section-3-1', 'PASS', 'plane')""",
            (task_id,),
        )
        detail = get_task(engine, task_id)
        assert detail["task"]["task_id"] == task_id
        assert detail["task"]["phase"] == "impl"
        assert detail["form"]["form_id"] == "bugfix"
        assert detail["form"]["form_version"] == 0
        assert detail["claim"]["status"] == "EXECUTING"
        assert detail["claim"]["worker_id"] == "worker-1"
        assert [d["gate"] for d in detail["decisions"]] == ["section-3-1"]
        assert detail["decisions"][0]["verdict"] == "PASS"
        with pytest.raises(ValueError):
            get_task(engine, "test-phase2-no-such-task")
    finally:
        engine.execute("DELETE FROM claims WHERE task_id = %s", (task_id,))
        engine.execute("DELETE FROM decisions WHERE task_id = %s", (task_id,))
        _delete_task(engine, task_id)
        engine.close()


@requires_db
def test_get_notices_pending_only_cursor_and_since() -> None:
    engine = connect(load_config().db_dsn)
    task_id = "test-phase2-notices"
    try:
        _insert_task(engine, task_id)
        now = now_epoch()
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body, is_pending, created_at)
               VALUES (%s, 'plane', 'gate decision', '{"gate": "plan-approval"}', true, %s),
                      (%s, 'plane', 'review verdict', '{"verdict": "PASS"}', true, %s),
                      (%s, 'worker', 'Q&A answer', '{"answer": "yes"}', false, %s)""",
            (task_id, now, task_id, now, task_id, now),
        )
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body, is_pending, created_at)
               VALUES (%s, 'plane', 'old', '{}', true, %s)""",
            (task_id, now_epoch() - 2 * 86400),
        )
        pending = get_notices(engine, recipient_role="plane")
        assert len(pending) == 3
        assert all(row["is_pending"] for row in pending)
        first = pending[0]["notice_id"]
        rest = get_notices(engine, recipient_role="plane", after_id=first)
        assert [row["notice_id"] for row in rest] == [row["notice_id"] for row in pending[1:]]
        recent = get_notices(engine, recipient_role="plane", since="2000-01-01T00:00:00")
        assert len(recent) == 3
        last_hour = get_notices(
            engine, recipient_role="plane",
            since=(pending[0]["created_at"][:19]),
        )
        assert len(last_hour) >= 2  # the two fresh rows; the 2-day-old one is excluded
        assert get_notices(engine, recipient_role="scoper") == []
    finally:
        engine.execute("DELETE FROM notices WHERE task_id = %s", (task_id,))
        _delete_task(engine, task_id)
        engine.close()


@requires_db
def test_get_inbox_cursor() -> None:
    engine = connect(load_config().db_dsn)
    task_id = "test-phase2-inbox"
    try:
        _insert_task(engine, task_id)
        engine.execute(
            """INSERT INTO inbox (task_id, sender, recipient_role, message_type, body, status)
               VALUES (%s, 'worker-1', 'plane', 'boundary surprise', '{"x": 1}', 'HELD'),
                      (%s, 'worker-1', 'plane', 'boundary surprise', '{"x": 2}', 'RELEASED')""",
            (task_id, task_id),
        )
        rows = get_inbox(engine, recipient_role="plane")
        mine = [row for row in rows if row["task_id"] == task_id]
        assert [row["status"] for row in mine] == ["HELD", "RELEASED"]
        after = get_inbox(engine, recipient_role="plane", after_id=mine[0]["inbox_id"])
        assert [row["inbox_id"] for row in after if row["task_id"] == task_id] == [mine[1]["inbox_id"]]
    finally:
        engine.execute("DELETE FROM inbox WHERE task_id = %s", (task_id,))
        _delete_task(engine, task_id)
        engine.close()


@requires_db
def test_list_forms_and_get_form() -> None:
    engine = connect(load_config().db_dsn)
    try:
        forms = list_forms(engine)
        assert [(f["form_id"], f["form_version"]) for f in forms] == [
            ("bugfix", 0), ("bugfix", 1), ("bugfix", 2), ("bugfix", 3), ("bugfix", 4), ("bugfix", 5),
            ("feature", 0), ("feature", 1), ("feature", 2), ("feature", 3),
            ("feature", 4), ("feature", 5), ("feature", 6),
            ("snippet-review", 0), ("snippet-review", 1), ("snippet-review", 2),
            ("snippet-review", 3), ("snippet-review", 4), ("snippet-review", 5),
        ]
        feature = get_form(engine, "feature")
        assert feature["form_id"] == "feature"
        assert feature["form_version"] == 6  # latest feature form
        assert len(feature["phases"]) == 17
        phase_names = [p["phase"] for p in feature["phases"]]
        assert "code-review" in phase_names and "section-3-1" not in phase_names
        assert "smoke-test" in phase_names and "manual-test" not in phase_names
        assert "plan-approval" in [g["gate"] for g in feature["gates"]]
        bugfix = get_form(engine, "bugfix")  # latest
        assert bugfix["form_id"] == "bugfix" and bugfix["form_version"] == 5
        bugfix_phases = {p["phase"]: p["status"] for p in bugfix["phases"]}
        assert bugfix["phases"][0]["phase"] == "intake"  # v3 first phase, plane-owned
        assert bugfix_phases["code-review"] == "WAITING_FOR_REVIEW"
        assert bugfix_phases["smoke-test"] == "IN_PROGRESS"
        assert "section-3-1" not in bugfix_phases
        assert "manual-test" not in bugfix_phases
        snippet = get_form(engine, "snippet-review")  # latest: v3
        assert snippet["form_version"] == 5
        snippet_phases = {p["phase"]: p["status"] for p in snippet["phases"]}
        assert snippet_phases["review-pass-1"] == "WAITING_FOR_REVIEW"
        assert snippet_phases["adjudication"] == "IN_PROGRESS"
        assert "delivery-approval" in snippet_phases
        with pytest.raises(ValueError):
            get_form(engine, "no-such-form")
    finally:
        engine.close()


@requires_db
def test_declare_role_blocks_different_role() -> None:
    engine = connect(load_config().db_dsn)
    pid, harness = 999991, "pytest"
    agent_id = f"{harness}:{pid}"
    try:
        row = declare_role(engine, "plane", pid=pid, harness=harness)
        assert row["agent_id"] == agent_id
        assert row["role"] == "plane"
        again = declare_role(engine, "plane", pid=pid, harness=harness)
        assert again["agent_id"] == agent_id  # same role: refresh, not an error
        with pytest.raises(RoleError):
            declare_role(engine, "worker", pid=pid, harness=harness)
        with pytest.raises(RoleError):
            declare_role(engine, "no-such-role", pid=pid, harness=harness)
    finally:
        engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))
        engine.close()


@requires_db
def test_register_agent_idempotent_and_node_check() -> None:
    engine = connect(load_config().db_dsn)
    pid, harness = 999992, "pytest"
    agent_id = f"{harness}:{pid}"
    # The node registration comes from install, not from the seeds — and
    # Phase 1's rollback test wipes it. Make sure the nodes row (and a
    # receipt) exists for the node this test uses.
    node_id = "test-phase2-node"
    try:
        engine.execute(
            "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s) "
            "ON CONFLICT (node_id) DO NOTHING",
            (node_id, now_epoch()),
        )
        engine.execute(
            """INSERT INTO init_receipts (node_id, harness, workflow_version)
               VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
            (node_id, harness, "7.0.0a0"),
        )
        with pytest.raises(RoleError):
            register_agent(engine, pid=pid, harness=harness, node_id="no-such-node")
        first = register_agent(engine, pid=pid, harness=harness, role="worker")
        assert first["agent_id"] == agent_id
        assert first["role"] == "worker"
        second = register_agent(engine, pid=pid, harness=harness)
        assert second["agent_id"] == agent_id
        assert second["role"] == "worker"  # re-register keeps the role
        third = register_agent(
            engine, pid=pid, harness=harness, role="worker", node_id=node_id
        )
        assert third["node_id"] == node_id
    finally:
        engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))
        engine.execute("DELETE FROM init_receipts WHERE node_id = %s", (node_id,))
        engine.execute("DELETE FROM nodes WHERE node_id = %s", (node_id,))
        engine.close()


def test_require_role_unclaimed_is_plane() -> None:
    # (DB-backed part needs the live cluster; the unclaimed=None case needs no DB.)
    assert require_role(None, None, "plane") == "plane"  # type: ignore[arg-type]
    if not _db_available():
        pytest.skip("no local Postgres")
    engine = connect(load_config().db_dsn)
    pid, harness = 999993, "pytest"
    agent_id = f"{harness}:{pid}"
    try:
        register_agent(engine, pid=pid, harness=harness, role="worker")
        with pytest.raises(RoleError):
            require_role(engine, agent_id, "plane")
        assert require_role(engine, agent_id, "worker", "plane") == "worker"
        assert require_role(engine, "pytest:unknown-pid", "plane") == "plane"
    finally:
        engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))
        engine.close()


@requires_db
def test_assembled_instruction_for_task() -> None:
    engine = connect(load_config().db_dsn)
    task_id = "test-phase2-assembled"
    try:
        _insert_task(engine, task_id, form_id="bugfix", status="IN_PROGRESS", phase="impl",
                     goal="fix the login 500")
        engine.execute("UPDATE tasks SET form_version=5 WHERE task_id=%s", (task_id,))
        text = compose_assembled_instruction(engine, "worker", task_id)
        assert "Your role — worker" in text
        assert "bugfix" in text
        assert task_id in text
        assert "IN_PROGRESS" in text and "impl" in text
        assert "impl (worker, gate code-review)" in text  # phase actor/gate
        assert "Transition table" not in text
        assert "ladder.hot" in text  # the config
        assert "Your callable tools are the MCP tools registered for your role:" in text
        assert "resolve_slot" in text
        assert "No decide_transition" in text
        with pytest.raises(ValueError):
            compose_assembled_instruction(engine, "worker", "test-phase2-no-such-task")
        with pytest.raises(ValueError):
            compose_assembled_instruction(engine, "no-such-role", task_id)
    finally:
        _delete_task(engine, task_id)
        engine.close()


@requires_db
def test_assembled_instruction_plane_no_task() -> None:
    engine = connect(load_config().db_dsn)
    try:
        text = compose_assembled_instruction(engine, "plane")
        assert "Your role — plane" in text
        assert "Transition table" not in text
        assert "ladder.hot" in text
        assert "create_task" in text
        assert "## 2. Your task and form" not in text
    finally:
        engine.close()


@requires_db
def test_mcp_server_in_process() -> None:
    """The /control-plane run, steps 2–6, against the in-process MCP server."""
    server = build_server()

    async def run() -> None:
        from mcp.client import Client

        async with Client(server) as client:
            tools = await client.list_tools()
            names = sorted(t.name for t in tools.tools)
            assert names == [
                "ack_decision",
                "ack_notice",
                "ask_qa",
                "claim",
                "closecheck",
                "create_task",
                "declare_role",
                "fill_decision",
                "get_artifact",
                "get_form",
                "get_inbox",
                "get_notices",
                "get_task",
                "health_check",
                "heartbeat",
                "list_forms",
                "list_tasks",
                "liveness",
                "load_config",
                "log_work",
                "metrics",
                "node_pause",
                "pending_area",
                "prepare_delivery",
                "ratify",
                "record_review",
                "register_agent",
                "release_claim",
                "release_decision",
                "request_review",
                "resolve_slot",
                "send_inbox",
                "spawn",
                "status",
                "submit_artifact",
                "transition",
                "update_task",
            ]
            # Step 3: read the plane template as a resource.
            res = await client.read_resource("workflow://instructions/plane")
            assert "Your role — plane" in res.contents[0].text
            # Step 4: read the assembled plane instruction (no task).
            asm = await client.read_resource("workflow://assembled/plane")
            assert "Your role — plane" in asm.contents[0].text
            assert "Precedence:" in asm.contents[0].text
            # Step 5: declare the plane role.
            declared = await client.call_tool(
                "declare_role",
                {"role": "plane", "pid": 999994, "harness": "pytest"},
            )
            assert declared.structured_content["role"] == "plane"
            # Step 6: read the state via the compact tools. (List results
            # arrive as structured_content {"result": [...]}, one TextContent
            # per item; an empty list has no content items at all.)
            tasks = await client.call_tool("list_tasks", {"project_id": PROJECT})
            assert tasks.structured_content == {"result": []}
            forms = await client.call_tool("list_forms", {})
            assert [f["form_id"] for f in forms.structured_content["result"]] == [
            "bugfix", "bugfix", "bugfix", "bugfix", "bugfix", "bugfix", "feature", "feature",
            "feature", "feature", "feature", "feature", "feature",
                "snippet-review", "snippet-review", "snippet-review", "snippet-review",
                "snippet-review", "snippet-review",
            ]
            form = await client.call_tool("get_form", {"form_id": "bugfix"})
            assert form.structured_content["form_id"] == "bugfix"
            notices = await client.call_tool("get_notices", {"recipient_role": "plane"})
            assert notices.structured_content == {"result": []}

    asyncio.run(run())
    engine = connect(load_config().db_dsn)
    try:
        engine.execute("DELETE FROM agents WHERE agent_id = 'pytest:999994'")
    finally:
        engine.close()
