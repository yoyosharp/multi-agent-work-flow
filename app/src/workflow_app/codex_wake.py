"""Codex queue wake — daemon push for agents with no in-session scheduler.

Codex has no CronCreate ladder and no wake-gate hook: a Codex worker
idle-blocked on a gate never wakes until a human pokes it. The daemon's
heartbeat job 2 closes that gap by queueing a message into the agent's
existing Codex session:

    codex queue --thread <session_id> --message <text>

Queue only — never `codex resume` / `exec resume` (those reopen or fork
a session; queue pushes into the live one). The subprocess is
platform-neutral: list argv, no shell, binary resolved with
shutil.which (config `codex_binary_path` overrides, PATH fallback), so
the same code runs on Linux and Windows.

Predicate mirrors wake.wake_needed with two deliberate differences:
spawn notices never trigger a queue (the harness adapter consumes them
to spawn; queueing the already-running agent for one is noise), and a
declared project scopes the pending rows (task-less rows stay visible).
Node pause follows wake.py: paused + not held queues the wind-down,
held on a paused node is not queued, resumed while held queues the
pick-back-up.

Push is event-driven, no backoff ladder (user ruling 2026-12-22):
queue exactly once per pending-signature change, never re-queue the
same signature on later heartbeats however much time passes. State
persists on the agents row (wake_pending_key = signature last
attempted, wake_queue_count = attempts for that signature,
wake_last_queued_at = delivery time for that signature, NULL while
undelivered) so a daemon restart does not re-queue. A failed attempt
is not delivery: retry next heartbeat, capped at MAX_QUEUE_FAILURES
consecutive failures per signature, then stop until the signature
changes.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from typing import Any, Callable

from workflow_app.config import STALE_AFTER
from workflow_app.db import Engine, now_epoch, parse_json

WAKE_MESSAGE = (
    "workflow wake: pull get_notices and get_inbox, act on pending, "
    "ack what you acted on"
)
QUEUE_TIMEOUT_SECONDS = 30
MAX_QUEUE_FAILURES = 5

# Roles that get queued. Helper is human-bound maintenance, never woken.
WAKE_ROLES = ("plane", "worker", "scoper", "reviewer")

Runner = Callable[[list[str]], Any]


def _config_value(engine: Engine, key: str) -> Any:
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' "
        "AND project_id IS NULL AND config_key = %s",
        (key,),
    )
    return parse_json(row["config_value"]) if row is not None else None


def _enabled(engine: Engine) -> bool:
    value = _config_value(engine, "codex_queue_wake")
    if value is None:
        return True  # default on, even before the seed/migration lands
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(value)


def _codex_binary(engine: Engine) -> str | None:
    configured = _config_value(engine, "codex_binary_path")
    name = str(configured).strip() if configured else "codex"
    return shutil.which(name) or (name if configured else None)


def _pending(engine: Engine, agent: dict[str, Any]) -> dict[str, Any]:
    """Pending wake-worthy rows for this agent + pause state.

    Returns counts/max-ids (the pending signature) and whether a wake
    is needed at all."""
    role = agent["role"]
    task_id = agent.get("task_id") if role in ("worker", "reviewer") else None
    project_id = agent.get("project_id")

    def scoped(table: str, extra: str) -> dict[str, Any]:
        # task_id columns: notices/inbox both carry a nullable task FK.
        if task_id:
            where = f"recipient_role = %s AND task_id = %s AND {extra}"
            params: tuple[Any, ...] = (role, task_id)
            join = ""
        elif project_id:
            join = f"LEFT JOIN tasks t ON t.task_id = {table}.task_id"
            where = (
                f"{table}.recipient_role = %s AND {extra} "
                f"AND ({table}.task_id IS NULL OR t.project_id = %s)"
            )
            params = (role, project_id)
        else:
            join = ""
            where = f"recipient_role = %s AND {extra}"
            params = (role,)
        id_col = "notice_id" if table == "notices" else "inbox_id"
        row = engine.fetchone(
            f"SELECT COUNT(*) AS n, MAX({table}.{id_col}) AS max_id "
            f"FROM {table} {join} WHERE {where}",
            params,
        )
        return {"n": int((row or {}).get("n") or 0),
                "max_id": (row or {}).get("max_id")}

    notices = scoped("notices", "notices.is_pending AND notices.notice_type <> 'spawn'")
    inbox = scoped("inbox", "inbox.status IN ('HELD', 'RELEASED')")

    from workflow_app.pause import is_node_paused

    paused = is_node_paused(engine, agent.get("node_id"))
    held = agent.get("held_at") is not None
    pause_wake = (paused and not held) or (not paused and held)
    held_on_paused = paused and held

    claim = False
    if role == "worker" and task_id and not held_on_paused:
        row = engine.fetchone(
            "SELECT COUNT(*) AS n FROM claims "
            "WHERE task_id = %s AND status = 'EXECUTING'",
            (task_id,),
        )
        claim = bool((row or {}).get("n"))

    needed = bool(notices["n"] or inbox["n"] or claim or pause_wake)
    if held_on_paused:
        # Wound down already; only the resume queues (pause_wake is
        # False here by construction, pending rows wait for resume).
        needed = False
    signature = (
        f"n{notices['n']}:{notices['max_id']}"
        f"|i{inbox['n']}:{inbox['max_id']}"
        f"|c{int(claim)}|p{int(paused)}h{int(held)}"
    )
    return {"needed": needed, "signature": signature,
            "notices": notices["n"], "inbox": inbox["n"]}


def _default_runner(argv: list[str]) -> Any:
    return subprocess.run(
        argv, timeout=QUEUE_TIMEOUT_SECONDS,
        capture_output=True, text=True, check=False,
    )


def queue_codex_wakes(
    engine: Engine,
    node_id: str | None = None,
    runner: Runner | None = None,
    now: int | None = None,
    logger: logging.Logger | None = None,
) -> list[dict[str, Any]]:
    """Heartbeat job 2: queue a wake into each live Codex agent on this
    node whose pending signature changed since the last delivery.
    Returns one result dict per queue attempt (empty when nothing
    queued). Never raises for a queue failure — logged, retried next
    heartbeat up to MAX_QUEUE_FAILURES per signature."""
    log = logger or logging.getLogger("workflow_app.codex_wake")
    if not _enabled(engine):
        return []
    now = now_epoch() if now is None else now
    fresh_after = now - STALE_AFTER * 60
    if node_id:
        agents = engine.fetchall(
            """SELECT * FROM agents
               WHERE harness = 'codex' AND session_id IS NOT NULL
                 AND session_id <> '' AND role = ANY(%s)
                 AND node_id = %s AND last_heartbeat >= %s""",
            (list(WAKE_ROLES), node_id, fresh_after),
        )
    else:
        agents = engine.fetchall(
            """SELECT * FROM agents
               WHERE harness = 'codex' AND session_id IS NOT NULL
                 AND session_id <> '' AND role = ANY(%s)
                 AND last_heartbeat >= %s""",
            (list(WAKE_ROLES), fresh_after),
        )
    results: list[dict[str, Any]] = []
    for agent in agents:
        pending = _pending(engine, agent)
        if not pending["needed"]:
            continue
        same_signature = agent.get("wake_pending_key") == pending["signature"]
        attempts = int(agent.get("wake_queue_count") or 0) if same_signature else 0
        if same_signature and agent.get("wake_last_queued_at") is not None:
            continue  # already delivered for this signature; event done
        if same_signature and attempts >= MAX_QUEUE_FAILURES:
            continue  # failure cap reached; wait for signature change
        binary = _codex_binary(engine)
        result: dict[str, Any] = {
            "agent_id": agent["agent_id"],
            "session_id": agent["session_id"],
            "queued": False,
        }
        if binary is None:
            result["error"] = "codex binary not found (config codex_binary_path / PATH)"
            log.warning("codex wake for %s skipped: %s",
                        agent["agent_id"], result["error"])
        else:
            argv = [binary, "queue", "--thread", str(agent["session_id"]),
                    "--message", WAKE_MESSAGE]
            try:
                proc = (runner or _default_runner)(argv)
                if proc.returncode == 0:
                    result["queued"] = True
                    log.info("codex wake queued: agent %s session %s "
                             "(pending notices %s, inbox %s)",
                             agent["agent_id"], agent["session_id"],
                             pending["notices"], pending["inbox"])
                else:
                    result["error"] = (
                        f"codex queue exited {proc.returncode}: "
                        f"{(getattr(proc, 'stderr', '') or '').strip()[:200]}"
                    )
                    log.warning("codex wake for %s failed: %s",
                                agent["agent_id"], result["error"])
            except Exception as exc:  # noqa: BLE001 — never kill the loop
                result["error"] = f"codex queue raised: {exc}"
                log.warning("codex wake for %s failed: %s",
                            agent["agent_id"], result["error"])
        # Record the attempt: wake_last_queued_at is the delivery
        # marker for this signature (NULL = undelivered, retry next
        # heartbeat until the failure cap).
        engine.execute(
            "UPDATE agents SET wake_last_queued_at = %s, "
            "wake_queue_count = %s, wake_pending_key = %s "
            "WHERE agent_id = %s",
            (now if result["queued"] else None, attempts + 1,
             pending["signature"], agent["agent_id"]),
        )
        results.append(result)
    return results
