"""Role identity — declare_role / register_agent and role enforcement.

Design (§2.4, §4): every agent declares its role at boot (replacing
declare-role.sh); the app records pid, harness, role, task. A running agent
registers itself with register_agent (human-launched agents, agents that
survived an app restart, agents on a node joining late, re-registration after
server recovery).

Rules carried over from v6:
- An unclaimed session is a plane by default; re-declaring a DIFFERENT role
  is blocked.
- Helper is human-declarable only (user ruling 2026-12-16): an agent
  cannot declare or register itself as helper. The human binds a session
  pid as helper from the board or the CLI (bind-helper); the binding is
  an agents row with bound_by='human' and the process start time recorded,
  exempt from heartbeat freshness — liveness is the process itself (pid
  alive, agent cmdline, start time unchanged, so pid reuse does not
  inherit the grant). While a pid is bound, declare_role / register_agent
  for that pid are refused until the human unbinds. The grant is
  human-owned in both directions.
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

import os
import subprocess
import uuid
from pathlib import Path
from typing import Any

from workflow_app.config import STALE_AFTER
from workflow_app.db import Engine, now_epoch, use_actor

ROLES = ("plane", "worker", "helper", "scoper")

# The roles an agent may declare for itself. Helper is not among them:
# only the human grants it, by binding the session pid (bind_helper).
AGENT_DECLARABLE_ROLES = ("plane", "worker", "scoper")

HELPER_REFUSAL = (
    "helper is human-declarable only: an agent cannot declare or register "
    "itself as helper. Ask the human to bind your session pid as helper "
    "from the board (Projects -> Helper binding) or the CLI "
    "(`workflow-app bind-helper --pid <pid> --harness <harness> "
    "--project-id <project-id>`)."
)


class RoleError(ValueError):
    """A role declaration or registration is refused."""


def compose_agent_id(pid: int | None, harness: str | None, cmdline: str | None = None) -> str:
    """The registered identity: pid + harness (+ cmdline when known)."""
    if pid is not None and harness:
        base = f"{harness}:{pid}"
        return f"{base}:{cmdline}" if cmdline else base
    return f"anon:{uuid.uuid4().hex}"


# --- live-process identity (helper binding liveness) -----------------------
# The guard hook scripts carry the same is_agent_cmd matcher in shell; a
# test diffs the two. These live here (not guard.py) because the helper
# binding lifecycle needs them and guard.py already imports from roles.

def is_agent_cmd(cmdline: str) -> bool:
    """The v6 agent-cmd matcher, extended for codex (kept identical in the
    hook scripts; a test diffs the two). argv0 basename is claude/codex, or
    sh|bash|dash|zsh|node + argv1 basename claude/codex."""
    parts = cmdline.split()
    if not parts:
        return False
    first = os.path.basename(parts[0])
    if first in ("claude", "codex"):
        return True
    if first in ("sh", "bash", "dash", "zsh", "node") and len(parts) > 1:
        return os.path.basename(parts[1]) in ("claude", "codex")
    return False


def proc_cmdline(pid: int) -> str:
    """The process cmdline (Linux /proc; Darwin ps). '' when unreadable."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def process_start_time(pid: int) -> int | None:
    """The process start time, stable for the life of the process and
    different for a later process reusing the pid. Linux: /proc/<pid>/stat
    starttime (clock ticks since boot). Darwin: `ps -o lstart=` as epoch
    seconds. None when it cannot be read."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        # comm (field 2) may contain spaces/parens; fields after the last
        # ')' start at field 3 (state), so starttime (field 22) is index 19.
        fields = stat.rsplit(")", 1)[1].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
        text = " ".join(out.stdout.split())
        if not text:
            return None
        from datetime import datetime

        return int(datetime.strptime(text, "%a %b %d %H:%M:%S %Y").timestamp())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def helper_binding_live(row: dict[str, Any]) -> bool:
    """True when a human-bound helper row still names the live process it
    was granted to: pid alive, cmdline is an agent CLI, and the process
    start time matches the recorded value (pid reuse fails the start-time
    check). Exempt from heartbeat freshness by design — a maintenance
    session may never call an MCP tool."""
    pid = row.get("pid")
    recorded = row.get("process_start_time")
    if not pid or recorded is None:
        return False
    pid = int(pid)
    if not pid_alive(pid):
        return False
    if not is_agent_cmd(proc_cmdline(pid)):
        return False
    return process_start_time(pid) == int(recorded)


def _check_pid(pid: int | None) -> None:
    """Reject pid 0 / negative pids (first-day phantom, 2026-12-17).

    A boot walk that finds no harness ancestor must not declare pid 0:
    it minted a phantom claude:0 agent row beside the real session.
    pid is optional (anon identity), but when given it must name a
    real process: a positive integer.
    """
    if pid is not None and pid <= 0:
        raise RoleError(
            f"pid {pid} is not a real process id — pass the harness "
            "process pid (walk up from $PPID to the claude/codex "
            "ancestor), or omit pid; pid 0 registers a phantom agent"
        )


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
    bound_by: str | None = None,
    process_start_time_value: int | None = None,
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
                last_heartbeat, registered_at, bound_by, process_start_time)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (agent_id) DO UPDATE
               SET pid = EXCLUDED.pid, harness = EXCLUDED.harness, role = EXCLUDED.role,
                   task_id = EXCLUDED.task_id, node_id = EXCLUDED.node_id,
                   project_id = EXCLUDED.project_id, last_heartbeat = EXCLUDED.last_heartbeat,
                   bound_by = EXCLUDED.bound_by,
                   process_start_time = EXCLUDED.process_start_time""",
            (agent_id, pid, harness, role, task_id, node_id, project_id, now, now,
             bound_by, process_start_time_value),
        )
    row = engine.fetchone("SELECT * FROM agents WHERE agent_id = %s", (agent_id,))
    assert row is not None  # inserted above, in the same transaction
    return row


def resolve_project_from_cwd(
    engine: Engine, cwd: str, node_id: str | None = None
) -> str:
    """Resolve the project for a session cwd (resolve, don't template):
    the project_locations repo that is the cwd or its longest ancestor.
    Refuses when the cwd is under no registered repo, or when different
    projects claim the same repo path and no node disambiguates."""
    cwd_abs = os.path.normpath(os.path.abspath(cwd))
    if node_id is not None:
        rows = engine.fetchall(
            "SELECT project_id, repo FROM project_locations WHERE node_id = %s",
            (node_id,),
        )
    else:
        rows = engine.fetchall(
            "SELECT project_id, repo FROM project_locations", ()
        )
    matches: list[tuple[int, str]] = []
    for row in rows:
        repo = os.path.normpath(os.path.abspath(str(row.get("repo") or "")))
        if cwd_abs == repo or cwd_abs.startswith(repo.rstrip("/") + "/"):
            matches.append((len(repo), str(row["project_id"])))
    if not matches:
        raise RoleError(
            f"cwd {cwd!r} is under no registered project repo"
            + (f" on node {node_id!r}" if node_id else "")
            + " — register the project first (workflow-app init), or "
            "declare with an explicit project_id"
        )
    longest = max(length for length, _ in matches)
    project_ids = sorted({pid for length, pid in matches if length == longest})
    if len(project_ids) > 1:
        raise RoleError(
            f"cwd {cwd!r} matches multiple projects {project_ids} — "
            "declare with an explicit project_id"
        )
    return project_ids[0]


def _bound_helper_row(engine: Engine, pid: int) -> dict[str, Any] | None:
    """The human-bound helper row for a pid, live or dead, or None."""
    return engine.fetchone(
        """SELECT * FROM agents
           WHERE pid = %s AND role = 'helper' AND bound_by = 'human'
           ORDER BY last_heartbeat DESC LIMIT 1""",
        (pid,),
    )


def _check_not_bound(engine: Engine, pid: int | None) -> None:
    """Refuse declare/register for a human-bound pid. A dead binding
    (process gone or pid reused) is cleared instead — the grant died
    with the process it named, and the new process must not be blocked
    by it or inherit it."""
    if pid is None:
        return
    row = _bound_helper_row(engine, pid)
    if row is None:
        return
    if helper_binding_live(row):
        raise RoleError(
            f"pid {pid} is bound as helper by the human — declare_role / "
            "register_agent are refused for a bound pid until the human "
            "unbinds it (board Projects -> Helper binding, or "
            "`workflow-app unbind-helper --pid "
            f"{pid}`)"
        )
    with engine.transaction():
        engine.execute("DELETE FROM agents WHERE agent_id = %s", (row["agent_id"],))


def bind_helper(
    engine: Engine,
    pid: int,
    harness: str,
    project_id: str,
    node_id: str | None = None,
) -> dict[str, Any]:
    """Bind a live session pid as helper (human action, board/CLI only —
    never an MCP tool). Records pid, harness, project, process start
    time, bound-by human. Refuses a pid that is not a live agent CLI
    process: the grant names a process, not a number."""
    from workflow_app.audit import record_audit

    use_actor("human")
    if harness not in ("claude", "codex"):
        raise RoleError(f"unknown harness {harness!r} (only claude and codex)")
    _check_pid(pid)
    if not pid_alive(pid):
        raise RoleError(f"pid {pid} is not alive — nothing to bind")
    cmdline = proc_cmdline(pid)
    if not is_agent_cmd(cmdline):
        raise RoleError(
            f"pid {pid} is not an agent CLI process (cmdline: {cmdline!r}) "
            "— refusing to bind a non-agent process as helper"
        )
    start_time = process_start_time(pid)
    if start_time is None:
        raise RoleError(
            f"cannot read the process start time for pid {pid} — "
            "refusing to bind without the pid-reuse check"
        )
    _check_node(engine, node_id)
    agent_id = compose_agent_id(pid, harness)
    with engine.transaction():
        row = _upsert_agent(
            engine, agent_id, pid, harness, "helper", None, node_id,
            project_id, bound_by="human", process_start_time_value=start_time,
        )
        record_audit(engine, "agent", agent_id, "bind-helper", "human")
    return row


def unbind_helper(
    engine: Engine, pid: int, harness: str | None = None
) -> dict[str, Any]:
    """Revoke the helper binding for a pid (human action). Deletes the
    helper row; the session falls back to the plane default. Returns
    {pid, unbound: [agent_id, ...]}."""
    from workflow_app.audit import record_audit

    use_actor("human")
    if harness:
        rows = engine.fetchall(
            "SELECT agent_id FROM agents WHERE pid = %s AND harness = %s "
            "AND role = 'helper'",
            (pid, harness),
        )
    else:
        rows = engine.fetchall(
            "SELECT agent_id FROM agents WHERE pid = %s AND role = 'helper'",
            (pid,),
        )
    unbound = [str(row["agent_id"]) for row in rows]
    with engine.transaction():
        for agent_id in unbound:
            engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))
            record_audit(engine, "agent", agent_id, "unbind-helper", "human")
    return {"pid": pid, "unbound": unbound}


def list_helper_bindings(engine: Engine) -> list[dict[str, Any]]:
    """All helper rows with computed liveness, for the board."""
    rows = engine.fetchall(
        "SELECT * FROM agents WHERE role = 'helper' ORDER BY pid", ()
    )
    out = []
    for row in rows:
        entry = dict(row)
        entry["live"] = bool(
            row.get("bound_by") == "human" and helper_binding_live(row)
        )
        out.append(entry)
    return out


def declare_role(
    engine: Engine,
    role: str,
    task_id: str | None = None,
    pid: int | None = None,
    harness: str | None = None,
    node_id: str | None = None,
    cmdline: str | None = None,
    project_id: str | None = None,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Declare this session's role. Re-declaring a DIFFERENT role is blocked.

    Returns the agents row (with last_heartbeat = now). An agent that never
    declares is a plane by default (see require_role).

    Helper cannot be declared here — it is human-declarable only (the
    human binds the session pid; see bind_helper). A pid the human has
    bound as helper cannot declare any role until unbound.

    A plane declares with project_id to claim the project it manages; a
    plane without a project_id has claimed nothing and its management tools
    refuse to act until it does. A worker declares with task_id — the task
    it will claim; a worker with no declared task_id claims nothing.

    When project_id is absent and cwd is given, the project is resolved
    from the cwd via project_locations (the declare-set commands pass
    their cwd; command bodies carry no baked-in project_id). An
    unregistered cwd is refused.
    """
    if role == "helper":
        raise RoleError(HELPER_REFUSAL)
    if role not in ROLES:
        raise RoleError(f"unknown role: {role!r} (expected one of {', '.join(ROLES)})")
    _check_pid(pid)
    _check_node(engine, node_id)
    _check_not_bound(engine, pid)
    if project_id is None and cwd:
        project_id = resolve_project_from_cwd(engine, cwd, node_id)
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

    Helper cannot be registered here — it is human-declarable only (see
    bind_helper). A pid the human has bound as helper cannot register
    until unbound; a registration that would keep a helper role (refresh
    of a helper row) is refused the same way.
    """
    if role == "helper":
        raise RoleError(HELPER_REFUSAL)
    _check_pid(pid)
    _check_node(engine, node_id)
    _check_not_bound(engine, pid)
    agent_id = agent_id or compose_agent_id(pid, harness, cmdline)
    use_actor(agent_id)
    existing = engine.fetchone("SELECT role FROM agents WHERE agent_id = %s", (agent_id,))
    if role is not None and role not in ROLES:
        raise RoleError(f"unknown role: {role!r} (expected one of {', '.join(ROLES)})")
    if existing is not None and existing["role"] == "helper":
        raise RoleError(HELPER_REFUSAL)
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
