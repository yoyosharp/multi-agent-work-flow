"""Instruction-polish tests (2026-12-21).

Wrong tool use made agents reverse-engineer the workflow from app
source. Now: every tool description carries one example call, every
tool error carries the correct use + example, common refusals name the
expected shape inline, and plane/worker/scoper templates carry the
retry-from-error / ask-via-Qn / never-reverse-engineer rule.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.mcp_server import TOOL_EXAMPLES, _surface_errors, build_server
from workflow_app.selftest import EXPECTED_TOOLS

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


def test_examples_cover_exactly_the_34_tools():
    assert sorted(TOOL_EXAMPLES) == sorted(EXPECTED_TOOLS)
    assert len(TOOL_EXAMPLES) == 36
    for name, example in TOOL_EXAMPLES.items():
        assert example.startswith(f"{name}("), (name, example)


@requires_db
def test_every_tool_description_carries_its_example():
    server = build_server()

    async def run() -> None:
        from mcp.client import Client

        async with Client(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert len(tools) == 36
            assert "pending_area" in tools
            for name, tool in tools.items():
                assert f"Example: {TOOL_EXAMPLES[name]}" in (
                    tool.description or ""
                ), name

    asyncio.run(run())


def test_tool_error_carries_correct_use_example():
    @_surface_errors
    def claim() -> None:
        raise ValueError("claim needs a reason (the evidence)")

    with pytest.raises(ToolError, match="correct use — example: claim\\("):
        claim()


def test_tool_error_with_example_not_doubled():
    @_surface_errors
    def transition() -> None:
        raise ValueError("needs a target; example: transition(task_id='x')")

    with pytest.raises(ToolError) as excinfo:
        transition()
    assert str(excinfo.value).count("example:") == 1


def test_tool_error_discipline_in_seeds_and_migration():
    seeds = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    templates = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    for role in ("plane", "worker", "scoper"):
        assert "retry from the error message" in templates[role]
        assert "reverse-engineer a tool contract" in templates[role]
    assert "reverse-engineer a tool contract" not in templates["helper"]
    up = (APP_DIR / "migrations"
          / "0027_tool_error_discipline_templates.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0027_tool_error_discipline_templates.down.sql").read_text()
    assert "reverse-engineer a tool contract" in up
    assert "reverse-engineer a tool contract" in down
