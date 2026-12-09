"""MCP server — the app as an MCP server (design §2.1).

The app serves its tools and its role instructions over MCP (harness-neutral:
Claude Code and Codex both speak it). Two transports, one server:
- stdio: `workflow-app mcp` — the harness spawns it per agent session.
- streamable-http: the daemon serves it on 127.0.0.1 (config.mcp_port) —
  the always-on app the agents connect to.

State lives in the DB, so the server itself is stateless: every tool call
opens a fresh engine connection, runs, and closes it. The tool logic lives in
workflow_app.tools / workflow_app.roles / workflow_app.assembly (plain
functions over the Engine port, testable without MCP); this module only wires
them to MCP tools and resources.

Resources (design §2.4, decision #13):
- workflow://instructions/{role} — the static role template (agent_roles).
- workflow://assembled/{role} — the assembled instruction without a task
  (the plane case: template + transition table + config).
- workflow://assembled/{role}/{task_id} — the assembled instruction for a
  task (template + the task's form at its recorded version + transition
  table + config + task state).

Relay vocabulary (Layer 5 Q2, decided at build time): the relay vocabulary
survives as the notice_type / message_type vocabulary — the change feed is
the transport, the relay types are the message kinds (Q&A answer, review
verdict, gate decision, ...). The change feed itself (push) is not built in
Phase 2; the read side (get_notices / get_inbox) is.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from mcp.server.mcpserver import MCPServer

from workflow_app import __version__
from workflow_app.assembly import compose_assembled_instruction
from workflow_app.config import Config, load_config
from workflow_app.db import Engine, connect
from workflow_app.roles import declare_role as _declare_role
from workflow_app.roles import register_agent as _register_agent
from workflow_app.tools import (
    get_form as _get_form,
)
from workflow_app.tools import (
    get_inbox as _get_inbox,
)
from workflow_app.tools import (
    get_notices as _get_notices,
)
from workflow_app.tools import (
    get_task as _get_task,
)
from workflow_app.tools import (
    list_forms as _list_forms,
)
from workflow_app.tools import (
    list_tasks as _list_tasks,
)


@contextmanager
def _engine(config: Config) -> Iterator[Engine]:
    engine = connect(config.db_dsn)
    try:
        yield engine
    finally:
        engine.close()


def build_server(config: Config | None = None) -> MCPServer:
    """Build the MCP server (tools + resources) for the given config."""
    cfg = config or load_config()
    server = MCPServer(
        name="workflow-app",
        version=__version__,
        instructions=(
            "The v7 workflow application. The plane orchestrates; the app "
            "provides the tools. Connect, load your role instructions from "
            "workflow://instructions/<role>, call declare_role, then work "
            "through the tools."
        ),
    )

    # -- Resources ---------------------------------------------------------
    @server.resource("workflow://instructions/{role}")
    def role_instructions(role: str) -> str:
        """The static role instruction template for a role."""
        with _engine(cfg) as engine:
            row = engine.fetchone(
                "SELECT template FROM agent_roles WHERE name = %s", (role,)
            )
        if row is None:
            raise ValueError(f"no such role: {role!r}")
        return row["template"]

    @server.resource("workflow://assembled/{role}")
    def assembled_no_task(role: str) -> str:
        """The assembled instruction for a role (no task — the plane case)."""
        with _engine(cfg) as engine:
            return compose_assembled_instruction(engine, role)

    @server.resource("workflow://assembled/{role}/{task_id}")
    def assembled_for_task(role: str, task_id: str) -> str:
        """The assembled instruction for a role on a task."""
        with _engine(cfg) as engine:
            return compose_assembled_instruction(engine, role, task_id)

    # -- Read tools ---------------------------------------------------------
    @server.tool()
    def list_tasks(
        status: str | None = None,
        form_id: str | None = None,
        project_id: str | None = None,
        after_id: str | None = None,
        since: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """List tasks, filtered by status / form / project, cursor-paginated."""
        with _engine(cfg) as engine:
            return _list_tasks(engine, status, form_id, project_id, after_id, since, limit)

    @server.tool()
    def get_task(task_id: str) -> dict[str, Any]:
        """One task's full story: task, form and version, phase, claim, gate verdicts."""
        with _engine(cfg) as engine:
            return _get_task(engine, task_id)

    @server.tool()
    def get_notices(
        recipient_role: str | None = None,
        after_id: int | None = None,
        since: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Pending-only notices, cursor-paginated. Reading does not consume them."""
        with _engine(cfg) as engine:
            return _get_notices(engine, recipient_role, after_id, since, limit)

    @server.tool()
    def get_inbox(
        recipient_role: str | None = None,
        after_id: int | None = None,
        since: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Inbox rows, cursor-paginated. Status is HELD / RELEASED / CONSUMED."""
        with _engine(cfg) as engine:
            return _get_inbox(engine, recipient_role, after_id, since, limit)

    @server.tool()
    def list_forms() -> list[dict[str, Any]]:
        """One summary row per (form_id, form_version): id, versions, phase/gate names."""
        with _engine(cfg) as engine:
            return _list_forms(engine)

    @server.tool()
    def get_form(form_id: str, form_version: int | None = None) -> dict[str, Any]:
        """The full form row. form_version None = the registry's latest version."""
        with _engine(cfg) as engine:
            return _get_form(engine, form_id, form_version)

    # -- Role identity ------------------------------------------------------
    @server.tool()
    def declare_role(
        role: str,
        task_id: str | None = None,
        pid: int | None = None,
        harness: str | None = None,
        node_id: str | None = None,
        cmdline: str | None = None,
    ) -> dict[str, Any]:
        """Declare this session's role. Re-declaring a DIFFERENT role is blocked."""
        with _engine(cfg) as engine:
            row = _declare_role(engine, role, task_id, pid, harness, node_id, cmdline)
        return _serialise_agent(row)

    @server.tool()
    def register_agent(
        agent_id: str | None = None,
        pid: int | None = None,
        harness: str | None = None,
        role: str | None = None,
        task_id: str | None = None,
        node_id: str | None = None,
        cmdline: str | None = None,
    ) -> dict[str, Any]:
        """Register a running agent (spawn, rejoin, or after app restart). Idempotent."""
        with _engine(cfg) as engine:
            row = _register_agent(engine, agent_id, pid, harness, role, task_id, node_id, cmdline)
        return _serialise_agent(row)

    return server


def _serialise_agent(row: dict[str, Any]) -> dict[str, Any]:
    from workflow_app.tools import _serialise

    return _serialise(row)


def serve_stdio(config: Config | None = None) -> None:
    """Run the MCP server over stdio (the harness spawns it per session)."""
    build_server(config).run(transport="stdio")


def serve_http(config: Config | None = None) -> None:
    """Run the MCP server over streamable HTTP on 127.0.0.1 (the daemon's shape)."""
    cfg = config or load_config()
    build_server(cfg).run(transport="streamable-http", host=cfg.board_host, port=cfg.mcp_port)
