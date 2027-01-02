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
spawn and agent_shutdown notices never trigger a queue (the adapter
consumes spawn notices; a shutdown notice is a successor record, and
waking the plane for its own shutdown record fed the 2027-01-02
pause/shutdown wake loop — it stays pending/readable via get_notices),
and a
declared project scopes the pending rows (task-less rows stay visible).
Node pause follows wake.py: paused + not held queues the wind-down,
held on a paused node is not queued, resumed while held queues the
pick-back-up.

Push is event-driven, no backoff ladder (user ruling 2026-12-22):
queue once per new pending high-water mark or work/pause state change,
never re-queue the same signature on later heartbeats however much time
passes. Acknowledgement lowers pending counts but does not create new
work, so it must not queue another wake. State persists on the agents
row (wake_pending_key = signature last attempted, wake_queue_count =
attempts for that signature, wake_last_queued_at = delivery time for
that signature, NULL while undelivered) so a daemon restart does not
re-queue. A failed attempt is not delivery: retry next heartbeat, capped
at MAX_QUEUE_FAILURES consecutive failures per signature, then stop
until the signature changes.
"""

from __future__ import annotations

import logging
import re
import zlib
import shutil
import subprocess
from typing import Any, Callable

from workflow_app.config import STALE_AFTER
from workflow_app.db import Engine, now_epoch, parse_json
from workflow_app.roles import agent_live

WAKE_MESSAGE = (
    "workflow wake: pull get_notices and get_inbox, act on pending "
    "(incl. recording any finished review-subagent verdict and "
    "routing/submitting any missing required artifact on a "
    "WAITING_FOR_REVIEW task; ETA wake point due => check the "
    "awaited result, extend heartbeat eta_seconds if still running), "
    "ack what you acted on"
)
QUEUE_TIMEOUT_SECONDS = 30
MAX_QUEUE_FAILURES = 5
# Unrecorded review slot reminder (2026-12-29/30 defect): the plane
# dispatches a harness-native review-subagent and ends its turn; Codex
# does not start a turn for the idle-thread subagent notification, and
# the assignment notice was already acked — so nothing woke the plane
# to record the verdict. An open slot (verdict IS NULL) older than
# this threshold is wake-worthy once per slot (signature r<id>).
REVIEW_REMINDER_AFTER_SECONDS = 180

# Roles that get queued. Helper is human-bound maintenance, never woken.
WAKE_ROLES = ("plane", "worker", "scoper")

Runner = Callable[[list[str]], Any]

_WAKE_KEY_V2_RE = re.compile(
    r"^v2\|n(\d+)\|i(\d+)\|c(\d+)\|p[01]h[01]$"
)
_WAKE_KEY_V3_RE = re.compile(
    r"^v3\|n(\d+)\|i(\d+)\|c(\d+)\|r(\d+)\|p[01]h[01]$"
)
_WAKE_KEY_V4_RE = re.compile(
    r"^v4\|n(\d+)\|i(\d+)\|c(\d+)\|r(\d+)\|a(\d+)\|p[01]h[01]$"
)
_WAKE_KEY_V5_RE = re.compile(
    r"^v5\|n(\d+)\|i(\d+)\|c(\d+)\|r(\d+)\|a(\d+)\|e(\d+)\|p[01]h[01]$"
)
_WAKE_KEY_V1_RE = re.compile(
    r"^n\d+:(None|\d+)\|i\d+:(None|\d+)\|c([01])\|p[01]h[01]$"
)


def _previous_wake_marks(raw_key: Any) -> tuple[int, int, int, int]:
    """Return last-delivered notice/inbox/claim/review high-water marks."""
    key = str(raw_key or "")
    match = (_WAKE_KEY_V5_RE.match(key) or _WAKE_KEY_V4_RE.match(key)
             or _WAKE_KEY_V3_RE.match(key))
    if match:
        return tuple(int(match.group(i)) for i in (1, 2, 3, 4))  # type: ignore[return-value]
    match = _WAKE_KEY_V2_RE.match(key)
    if match:
        return int(match.group(1)), int(match.group(2)), int(match.group(3)), 0
    match = _WAKE_KEY_V1_RE.match(key)
    if match:
        notice = 0 if match.group(1) == "None" else int(match.group(1))
        inbox = 0 if match.group(2) == "None" else int(match.group(2))
        return notice, inbox, int(match.group(3)), 0
    return 0, 0, 0, 0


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


def _pending(engine: Engine, agent: dict[str, Any],
             now: int | None = None) -> dict[str, Any]:
    """Pending wake-worthy rows for this agent + pause state.

    Returns the current counts/high-water ids and whether a wake is
    needed at all. The caller combines the ids with the previously
    delivered marks so acknowledgements do not retrigger a wake."""
    role = agent["role"]
    task_id = agent.get("task_id") if role == "worker" else None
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

    notices = scoped(
        "notices",
        "notices.is_pending AND notices.notice_type NOT IN "
        "('spawn', 'agent_shutdown')")
    inbox = scoped("inbox", "inbox.status IN ('HELD', 'RELEASED')")

    from workflow_app.pause import is_node_paused

    paused = is_node_paused(engine, agent.get("node_id"))
    held = agent.get("held_at") is not None
    pause_wake = (paused and not held) or (not paused and held)
    held_on_paused = paused and held

    claim_max = 0
    if role == "worker" and task_id and not held_on_paused:
        row = engine.fetchone(
            "SELECT MAX(claim_id) AS max_id FROM claims "
            "WHERE task_id = %s AND worker_id = %s "
            "AND status = 'EXECUTING'",
            (task_id, agent["agent_id"]),
        )
        claim_max = int((row or {}).get("max_id") or 0)

    # Open review slots awaiting record_review (plane only): aged past
    # the reminder threshold so a still-running subagent is not poked
    # instantly, scoped to the plane's project when declared.
    review_max = 0
    if role == "plane" and not held_on_paused:
        cutoff = (now_epoch() if now is None else now) \
            - REVIEW_REMINDER_AFTER_SECONDS
        if project_id:
            row = engine.fetchone(
                """SELECT MAX(r.review_id) AS max_id FROM reviews r
                   JOIN tasks t ON t.task_id = r.task_id
                   WHERE r.verdict IS NULL AND r.created_at <= %s
                     AND t.project_id = %s
                     AND t.status NOT IN ('DONE', 'DELIVERED', 'CANCEL')""",
                (cutoff, project_id),
            )
        else:
            row = engine.fetchone(
                """SELECT MAX(r.review_id) AS max_id FROM reviews r
                   JOIN tasks t ON t.task_id = r.task_id
                   WHERE r.verdict IS NULL AND r.created_at <= %s
                     AND t.status NOT IN ('DONE', 'DELIVERED', 'CANCEL')""",
                (cutoff,),
            )
        review_max = int((row or {}).get("max_id") or 0)

    # Stuck WAITING_FOR_REVIEW + missing required artifact (plane
    # routes/surfaces, worker produces): digest of task/phase/missing/
    # updated_at so one wake per stuck state, re-armed when it changes.
    stuck_digest = 0
    if role in ("plane", "worker") and not held_on_paused:
        from workflow_app.wake import stuck_waiting_missing

        stuck = stuck_waiting_missing(
            engine,
            project_id=project_id if role == "plane" else None,
            task_id=task_id if role == "worker" else None,
            now=now,
        ) if role == "plane" or task_id else []
        if stuck:
            raw = ";".join(
                f"{i['task_id']}:{i['phase']}:{','.join(i['missing'])}"
                f":{i['updated_at']}" for i in stuck)
            stuck_digest = zlib.crc32(raw.encode()) or 1

    # ETA wake point due (+grace/backoff bucket): nudge the waiter.
    eta_digest = 0
    if not held_on_paused:
        from workflow_app.wake import eta_due
        due = eta_due(engine, agent, now=now)
        if due:
            eta_digest = zlib.crc32(
                f"{agent['agent_id']}:{due['eta_at']}:{due['bucket']}"
                .encode()) or 1
    needed = bool(notices["n"] or inbox["n"] or claim_max or review_max
                  or stuck_digest or eta_digest or pause_wake)
    if held_on_paused:
        # Wound down already; only the resume queues (pause_wake is
        # False here by construction, pending rows wait for resume).
        needed = False
    return {
        "needed": needed,
        "notices": notices["n"],
        "inbox": inbox["n"],
        "notice_max": int(notices["max_id"] or 0),
        "inbox_max": int(inbox["max_id"] or 0),
        "claim_max": claim_max,
        "review_max": review_max,
        "stuck_digest": stuck_digest,
        "eta_digest": eta_digest,
        "paused": paused,
        "held": held,
    }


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
    if node_id:
        agents = engine.fetchall(
            """SELECT a.*,
                      (SELECT MAX(w.created_at) FROM worklog w
                       WHERE w.agent_id = a.agent_id) AS last_worklog
               FROM agents a
               WHERE a.harness = 'codex' AND a.session_id IS NOT NULL
                 AND a.session_id <> '' AND a.role = ANY(%s)
                 AND a.node_id = %s""",
            (list(WAKE_ROLES), node_id),
        )
    else:
        agents = engine.fetchall(
            """SELECT a.*,
                      (SELECT MAX(w.created_at) FROM worklog w
                       WHERE w.agent_id = a.agent_id) AS last_worklog
               FROM agents a
               WHERE a.harness = 'codex' AND a.session_id IS NOT NULL
                 AND a.session_id <> '' AND a.role = ANY(%s)""",
            (list(WAKE_ROLES),),
        )
    results: list[dict[str, Any]] = []
    for agent in agents:
        # A waiting Codex session (e.g. the plane while a worker runs a
        # long task) does not heartbeat; keep it wakeable while its
        # process is alive, even if the heartbeat aged out.
        if not agent_live(
            agent, now=now, stale_after=STALE_AFTER,
            worklog_at=agent.get("last_worklog"),
        ):
            continue
        pending = _pending(engine, agent, now=now)
        if not pending["needed"]:
            continue
        prev_notice, prev_inbox, prev_claim, prev_review = _previous_wake_marks(
            agent.get("wake_pending_key")
        )
        signature = (
            f"v5|n{max(prev_notice, pending['notice_max'])}"
            f"|i{max(prev_inbox, pending['inbox_max'])}"
            f"|c{max(prev_claim, pending['claim_max'])}"
            f"|r{max(prev_review, pending['review_max'])}"
            f"|a{pending['stuck_digest']}|e{pending['eta_digest']}"
            f"|p{int(pending['paused'])}h{int(pending['held'])}"
        )
        same_signature = agent.get("wake_pending_key") == signature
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
                             "(pending notices %s, inbox %s, review %s)",
                             agent["agent_id"], agent["session_id"],
                             pending["notices"], pending["inbox"],
                             pending["review_max"])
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
             signature, agent["agent_id"]),
        )
        results.append(result)
    return results
