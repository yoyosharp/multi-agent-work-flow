"""Context-tax role filter (2026-12-29): per-role MCP tool exposure.

Default server still serves all 37 tools (contract unchanged); a
role-filtered server exposes exactly ROLE_TOOL_NAMES[role], and the
union over roles is the full set so no tool becomes unreachable.
"""
from __future__ import annotations

import asyncio
import functools
import json

import pytest

from workflow_app.assembly import ROLE_TOOL_NAMES
from workflow_app.config import Config
from workflow_app.mcp_server import build_server
from workflow_app.selftest import EXPECTED_TOOLS


@functools.lru_cache(maxsize=None)
def _tools(role: str | None) -> tuple:
    async def run() -> list:
        from mcp.client import Client

        async with Client(build_server(Config(), role=role)) as client:
            return tuple((await client.list_tools()).tools)

    return asyncio.run(run())


def _schema_chars(tools: list) -> int:
    return sum(
        len(json.dumps(
            {"name": t.name, "description": t.description,
             "inputSchema": t.input_schema},
            separators=(",", ":")))
        for t in tools
    )


def test_default_server_serves_all_tools() -> None:
    assert sorted(t.name for t in _tools(None)) == EXPECTED_TOOLS
    # Union over roles is the full set: no tool becomes unreachable.
    assert set().union(*ROLE_TOOL_NAMES.values()) == set(EXPECTED_TOOLS)


@pytest.mark.parametrize("role", sorted(ROLE_TOOL_NAMES))
def test_role_server_exposes_exactly_role_tools(role: str) -> None:
    tools = _tools(role)
    assert sorted(t.name for t in tools) == sorted(ROLE_TOOL_NAMES[role])
    # The trim must actually save schema chars vs the full set.
    assert _schema_chars(tools) < _schema_chars(_tools(None))



def test_worker_cannot_see_plane_only_tools() -> None:
    names = {t.name for t in _tools("worker")}
    assert not names & {
        "create_task", "transition", "spawn", "ratify", "fill_decision",
        "request_review", "record_review", "node_pause", "release_claim",
    }
    assert {"claim", "submit_artifact", "declare_role"} <= names


def test_unknown_role_refused() -> None:
    with pytest.raises(ValueError, match="unknown MCP role filter"):
        build_server(Config(), role="reviewer")
