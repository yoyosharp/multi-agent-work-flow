"""Role identity — declare_role / register_agent and role enforcement.

Design (§2.4, §4): every agent declares its role at boot (replacing
declare-role.sh); the app records pid, harness, role, task. A running agent
registers itself with register_agent (human-launched agents, agents that
survived an app restart, agents on a node joining late, re-registration after
server recovery).

Rules carried over from v6:
- An unclaimed session is a plane by default; re-declaring a DIFFERENT role
  is blocked.
- The node must be registered via install before its agents register (Phase 1
  note: agents.node_id is a FK to nodes.node_id, so the DB enforces it too).
- A plane claims a project by declaring with project_id; for a running
  orchestration unit (node_id, project_id) is unique — one live plane per
  (node, project). A stale plane (heartbeat older than stale_after) does not
  block, and a plane re-declaring a different project releases the old one.
- A worker claims only the task it declared (enforced in worker.claim).
- The agent identity is pid + harness (+ cmdline when the caller knows it);
  the registered identity is preferred over a comm check, so node launchers
  register correctly (v6.6.10 lock-refresh pid gate, carried over).

Role enforcement: workers call MCP directly, and the restriction is enforced
by the app per role, not by trust. Tools that need a role call require_role()
with the caller's agent_id. An unregistered caller counts as the plane
(unclaimed = plane); a registered caller must hold one of the required roles.
"""

from __future__ import annotations

import uuid
from typing import Any

from workflow_app.config import STALE_AFTER
from workflow_app.db import Engine, now_epoch, use_actor

ROLES = ("plane", "worker", "helper", "scoper")


class RoleError(ValueError):
    """A role declaration or registration is refused."""


def compose_agent_id(pid: int | None, harness: str | None, cmdline: str | None = None) -> str:
    """The registered identity: pid + harness (+ cmdline when known)."""
    if pid is not None and harness:
        base = f"{harness}:{pid}"
        return f"{base}:{cmdline}" if cmdline else base
    return f"anon:{uuid.uuid4().hex}"


def _node_is_registered(engine: Engine, node_id: str) -> bool:
    """True when install registered the node (a row in the nodes table)."""
    row = engine.fetchone("SELECT 1 AS ok FROM nodes WHERE node_id = %s", (node_id,))
    return row is not None


def _check_node(engine: Engine, node_id: str | None) -> None:
    if node_id is not None and not _node_is_registered(engine, node_id):
        raise RoleError(f"node {node_id!r} is not registered via install")


def _ladder_value(engine: Engine, key: str, default: int) -> int:
    """A ladder constant from the global config, falling back to the default."""
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' AND config_key = %s",
        (f"ladder.{key}",),
    )
    if row is None:
        return default
    try:
        return int(row["config_value"])
    except (TypeError, ValueError):
        return default


def _check_plane_uniqueness(
    engine: Engine, agent_id: str, node_id: str, project_id: str
) -> None:
    """Refuse when another LIVE plane on this node already holds the project.

    (node_id, project_id) is unique among running orchestration units: two
    planes on the same node cannot claim the same project at the same time.
    A stale plane (heartbeat older than stale_after) does not block — it has
    effectively released the project. Re-declaring the same project by the
    same agent is fine (self is excluded).
    """
    stale_after = _ladder_value(engine, "stale_after", STALE_AFTER)
    threshold = now_epoch() - stale_after * 60
    clash = engine.fetchone(
        """SELECT agent_id FROM agents
           WHERE role = 'plane' AND node_id = %s AND project_id = %s
             AND agent_id <> %s AND last_heartbeat IS NOT NULL
             AND last_heartbeat > %s""",
        (node_id, project_id, agent_id, threshold),
    )
    if clash is not None:
        raise RoleError(
            f"project {project_id!r} is already claimed by live plane "
            f"{clash['agent_id']!r} on node {node_id!r}"
        )


def _upsert_agent(
    engine: Engine,
    agent_id: str,
    pid: int | None,
    harness: str | None,
    role: str,
    task_id: str | None,
    node_id: str | None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Insert or refresh the agents row for this identity. Returns the row."""
    if project_id is not None:
        project = engine.fetchone(
            "SELECT 1 AS ok FROM projects WHERE project_id = %s", (project_id,)
        )
        if project is None:
            raise RoleError(f"unknown project: {project_id!r}")
    if role == "plane" and project_id is not None and node_id is not None:
        _check_plane_uniqueness(engine, agent_id, node_id, project_id)
    now = now_epoch()
    with engine.transaction():
        engine.execute(
            """INSERT INTO agents
               (agent_id, pid, harness, role, task_id, node_id, project_id,
                last_heartbeat, registered_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (agent_id) DO UPDATE
               SET pid = EXCLUDED.pid, harness = EXCLUDED.harness, role = EXCLUDED.role,
                   task_id = EXCLUDED.task_id, node_id = EXCLUDED.node_id,
                   project_id = EXCLUDED.project_id, last_heartbeat = EXCLUDED.last_heartbeat""",
            (agent_id, pid, harness, role, task_id, node_id, project_id, now, now),
        )
    row = engine.fetchone("SELECT * FROM agents WHERE agent_id = %s", (agent_id,))
    assert row is not None  # inserted above, in the same transaction
    return row


def declare_role(
    engine: Engine,
    role: str,
    task_id: str | None = None,
    pid: int | None = None,
    harness: str | None = None,
    node_id: str | None = None,
    cmdline: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Declare this session's role. Re-declaring a DIFFERENT role is blocked.

    Returns the agents row (with last_heartbeat = now). An agent that never
    declares is a plane by default (see require_role).

    A plane declares with project_id to claim the project it manages; a
    plane without a project_id has claimed nothing and its management tools
    refuse to act until it does. A worker declares with task_id — the task
    it will claim; a worker with no declared task_id claims nothing.
    """
    if role not in ROLES:
        raise RoleError(f"unknown role: {role!r} (expected one of {', '.join(ROLES)})")
    _check_node(engine, node_id)
    agent_id = compose_agent_id(pid, harness, cmdline)
    use_actor(agent_id)
    existing = engine.fetchone("SELECT role FROM agents WHERE agent_id = %s", (agent_id,))
    if existing is not None and existing["role"] != role:
        raise RoleError(
            f"agent {agent_id} already declared as {existing['role']!r}; "
            f"re-declaring a different role ({role!r}) is blocked"
        )
    return _upsert_agent(engine, agent_id, pid, harness, role, task_id, node_id, project_id)


def register_agent(
    engine: Engine,
    agent_id: str | None = None,
    pid: int | None = None,
    harness: str | None = None,
    role: str | None = None,
    task_id: str | None = None,
    node_id: str | None = None,
    cmdline: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Register a running agent (spawn, rejoin, or after app restart).

    Idempotent: re-registering the same identity refreshes last_heartbeat and
    keeps the existing role unless a new one is given. A fresh registration
    without a role defaults to plane (unclaimed = plane).
    """
    _check_node(engine, node_id)
    agent_id = agent_id or compose_agent_id(pid, harness, cmdline)
    use_actor(agent_id)
    existing = engine.fetchone("SELECT role FROM agents WHERE agent_id = %s", (agent_id,))
    if role is not None and role not in ROLES:
        raise RoleError(f"unknown role: {role!r} (expected one of {', '.join(ROLES)})")
    effective_role = role or (existing["role"] if existing is not None else "plane")
    return _upsert_agent(engine, agent_id, pid, harness, effective_role, task_id, node_id, project_id)


def require_role(engine: Engine, agent_id: str | None, *roles: str) -> str:
    """Return the caller's role, or raise if it is not one of the required roles.

    An unregistered caller (no agent_id, or no agents row) counts as the plane
    — an unclaimed session is a plane by default.
    """
    if agent_id is None:
        caller_role = "plane"
    else:
        row = engine.fetchone("SELECT role FROM agents WHERE agent_id = %s", (agent_id,))
        caller_role = row["role"] if row is not None else "plane"
    if caller_role not in roles:
        raise RoleError(
            f"role {caller_role!r} may not call this tool (requires one of {', '.join(roles)})"
        )
    return caller_role
