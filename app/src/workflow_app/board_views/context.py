"""Explicit caller context for board view-models and commands.

The board is the human's cross-project surface. Every public builder and
command takes a ``CallerContext``; declared-agent callers are refused so
the board surface can never become a scoping bypass for agents.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from workflow_app.board_views.errors import BoardAccessRefused

CallerKind = Literal["human", "declared_agent"]


@dataclass(frozen=True)
class CallerContext:
    kind: CallerKind
    agent_id: str | None = None
    task_id: str | None = None
    project_id: str | None = None
    node_id: str | None = None

    @property
    def is_human(self) -> bool:
        return self.kind == "human"


def human_caller(
    node_id: str | None = None,
    project_id: str | None = None,
    task_id: str | None = None,
) -> CallerContext:
    return CallerContext(
        kind="human",
        node_id=node_id,
        project_id=project_id,
        task_id=task_id,
    )


def declared_agent_caller(
    agent_id: str,
    *,
    task_id: str | None = None,
    project_id: str | None = None,
    node_id: str | None = None,
) -> CallerContext:
    if not agent_id:
        raise ValueError("declared_agent_caller needs a non-empty agent_id")
    return CallerContext(
        kind="declared_agent",
        agent_id=agent_id,
        task_id=task_id,
        project_id=project_id,
        node_id=node_id,
    )


def require_human(caller: CallerContext | None) -> CallerContext:
    """Refuse anything but an explicit human caller."""
    if caller is None or not isinstance(caller, CallerContext):
        raise BoardAccessRefused(
            "board view-models and commands require an explicit human caller"
        )
    if caller.kind != "human":
        raise BoardAccessRefused(
            "board surface is human-only; declared-agent callers are refused "
            "(agent MCP reads stay project-scoped)"
        )
    return caller
