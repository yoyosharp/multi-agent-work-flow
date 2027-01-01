"""Worker tools — the worker acts, the tool executes and reports (design §4).

Phase 4 ships: claim, submit_artifact, log_work, send_inbox, ask_qa,
record_review, heartbeat, liveness, ack_decision, ack_notice. The plane stays the
orchestrator; these tools are the worker's half of the contract.

Role enforcement: claim, log_work, send_inbox are worker-only
(require_role); submit_artifact is worker-only on worker-actor phases and
plane-allowed on plane-actor phases (feature intake/charter are
plane-owned); ask_qa is worker + reviewer + plane (plane on plane-owned
phases); record_review is reviewer-only (2026-12-23 A0: slot-bound, no claim, author-conflict
refusal — the reviewer authors Fn slots). ack_decision and
ack_notice are the addressed role's tools: the recipient role acks its
own inbox rows (fix round 4) and notices — plane escalations and
migration-era diff notices included, which previously could never be
consumed and kept every wake passing the wake-gate. heartbeat is open to any registered agent (a plane heartbeats
too). liveness is plane + worker (the plane checks a worker's liveness; a
worker may check its own).

Implementation choices inside decided contracts (not design decisions):
(1) claim() is the worker's DECLARE. It requires the claimed phase to be
the task's current phase — ratify() already refuses a claim whose phase
does not match the task's phase ("the plane moves the task to the phase
first, via transition"), so a claim on any other phase could never be
ratified. A refused DECLARE is recorded as a DENIED claim row with the
reason (DENIED is a claim status in the design's token lifecycle), so the
refusal is visible in the audit trail. Two DECLAREs for the same
task + phase are serialised with a transaction-level advisory lock on the
task, so the first claim wins atomically; the loser is DENIED with the
reason. Resource-token overlap with a holding claim on the same task is
also DENIED — the design's "concurrency iff write domains AND resource
tokens disjoint" rule, checked directly.
(2) submit_artifact() requires the worker to hold a claim (DECLARED or
EXECUTING) for the task + phase — the worker's write domain is its claimed
phase. Row-kind artifacts (qa.md, review.md, manual-testing.md) are NOT
submitted here: they live in their own tables and are recorded by their
own tools (ask_qa, record_review, fill_decision in Phase 5); submitting
one refuses with the tool to use. "impl-commits" / "fix-commits" /
"TEST_-commits" take a JSON array of commit SHAs in content_ref (the
convention prepare_delivery reads). Re-submitting an artifact updates the
row (the latest content wins) — a fix round re-submits.
(3) record_review() records the verdict in the reviews row — that verdict
IS the gate verdict for the review phase — and notifies the plane with a
notice (notice_type "review_recorded"). The task moving on or returning
to fix is transition's job (blocked); record_review records the verdict,
it does not move the task.
(4) liveness() reports heartbeat age, worklog time and process evidence.
Live = either signal within stale_after (ladder.stale_after, default 30
minutes) or the local harness process is still alive — one live signal
covers the others. Phase 6 builds the watcher that acts on this; Phase 4
ships the read side.
(5) Audit: claim, submit_artifact, record_review and ack_decision are
audited (they change governance state: claims, artifacts, review verdicts,
decision consumption). log_work, send_inbox, ask_qa and heartbeat are NOT
audited — the row they create IS the record (worklog / inbox / qa / agents
are append-only tables with timestamps); auditing them would double-write
message traffic into the governance log.
(6) ask_qa() creates the question (status OPEN). No tool answers it yet:
the design's tool list has ask_qa for the worker and no answer tool for
the plane — the plane answers through the board / inbox, or a future
tool. Noted in the build log as an observation, not a block.

What Phase 4 does NOT verify: the full task run to DONE (create -> claim
-> ... -> DONE). transition is blocked by the user's undecided phase ->
status rule, so the task's phase never moves and the run cannot complete.
Each tool below is verified individually (unit tests + live stdio); the
full run is verified when the transition rule is decided.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

from workflow_app.audit import record_audit
from workflow_app.db import Engine, epoch_to_iso, now_epoch, parse_json, parse_json_fields, serialise_row, use_actor
from workflow_app.stale import (
    PARKED_STATUS,
    adjudicated_status_update,
    require_not_parked,
    touch_task,
)
from workflow_app.evidence import tokens_overlap
from workflow_app.notices import claim_change_notice, emit_notice
from workflow_app.pause import node_pause_state, require_agent_not_paused
from workflow_app.roles import ROLES, RoleError, agent_live, pid_alive, require_role

# Statuses in which a claim counts as holding the task + phase.
HOLDING_CLAIM_STATUSES = ("DECLARED", "EXECUTING")

# Review verdicts (the design's gate verdicts for a review slot).
REVIEW_VERDICTS = ("PASS", "FAIL")

# Row-kind artifacts and the tool that records each one (submit_artifact
# refuses these — see the module docstring).
ROW_ARTIFACT_TOOLS = {
    "qa.md": "ask_qa",
    "review.md": "record_review",
    "manual-testing.md": "fill_decision (Phase 5)",
}

# Document artifacts whose content_ref is a JSON array of commit SHAs.
COMMIT_LIST_ARTIFACTS = ("impl-commits", "fix-commits", "TEST_-commits", "test-commits")

# Earlier-phase report/evidence documents a current-phase claim holder
# may SUPERSEDE when a review finding's remedy is corrected report text
# (2027-01-01 drift: report-impl.md could not be corrected during fix).
# Deliberately narrow: plan.md / sdd-ledger are the approved spec,
# commit lists are phase evidence of record, intake/charter are
# plane-owned — none of those may be rewritten from a later phase.
SUPERSEDABLE_ARTIFACTS = frozenset({
    "report-impl.md", "report-test.md", "evidence-api.md",
})
_MANUAL_EVIDENCE_RE = re.compile(r"manual-test-evidence(?:-\d+)?\.md")


def _is_supersedable_artifact(name: str) -> bool:
    return name in SUPERSEDABLE_ARTIFACTS or bool(
        _MANUAL_EVIDENCE_RE.fullmatch(name))

# Artifact size budget (2026-12-21): submit_artifact warns — never
# refuses — when an artifact exceeds the configured budget. The value
# lives in config (artifact_budget_chars, global default seeded,
# project row overrides); a charter line `artifact_budget_chars: <n>`
# in task.goal overrides both. This constant is only the fallback
# when no config row exists (pre-0029 DB).
DEFAULT_ARTIFACT_BUDGET_CHARS = 8000
_CHARTER_BUDGET_RE = re.compile(r"artifact_budget_chars\s*[:=]\s*(\d+)")


def _serialise(row: dict[str, Any]) -> dict[str, Any]:
    """Make a DB row JSON-serializable (datetimes / epoch ints -> ISO strings)."""
    return serialise_row(row) or {}


def _task_or_raise(engine: Engine, task_id: str) -> dict[str, Any]:
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal
           FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r}")
    return task


def _form(engine: Engine, form_id: str, form_version: int) -> dict[str, Any]:
    row = engine.fetchone(
        """SELECT form_id, form_version, phases, gates, artifacts
           FROM forms WHERE form_id = %s AND form_version = %s""",
        (form_id, form_version),
    )
    if row is None:
        raise ValueError(f"no such form: {form_id!r} (version {form_version})")
    # The form's JSON columns are stored as TEXT (design §3.1): parse them
    # back into lists at the fetch site.
    return parse_json_fields(row, "phases", "gates", "artifacts")


def _phase_names(form: dict[str, Any]) -> list[str]:
    return [entry.get("phase") for entry in form.get("phases") or []]


def _phase_actor(form: dict[str, Any], phase: str) -> str | None:
    entry = next(
        (item for item in form.get("phases") or []
         if item.get("phase") == phase),
        None,
    )
    return entry.get("actor") if entry is not None else None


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


def _worker_stale(engine: Engine, worker_id: str, stale_after: int) -> bool:
    """True when a worker has no live signal and no live harness process.

    This is the same shared verdict liveness() reports: heartbeat or
    worklog within stale_after, or a live local harness process. No
    signal and no live process counts as stale.
    """
    now = now_epoch()
    agent = engine.fetchone(
        """SELECT pid, harness, node_id, last_heartbeat
           FROM agents WHERE agent_id = %s""",
        (worker_id,),
    )
    wl = engine.fetchone(
        "SELECT MAX(created_at) AS at FROM worklog WHERE agent_id = %s",
        (worker_id,),
    )
    return not agent_live(
        agent, now=now, stale_after=stale_after,
        worklog_at=wl["at"] if wl is not None else None,
    )


def _take_over_stale(
    engine: Engine, claim_id: int, worker_id: str,
    task_id: str | None = None, phase: str | None = None,
) -> None:
    """Mark a holding claim STALE (its worker is stale by both signals) and
    audit the takeover. The plane may then spawn a replacement for the dead
    worker; the stale claim no longer blocks a new claim. Claim-change
    signal (B5): a revoke notice to the plane and to the displaced worker
    seat, so neither learns of the takeover only by re-reading state."""
    engine.execute(
        "UPDATE claims SET status = 'STALE' WHERE claim_id = %s", (claim_id,)
    )
    record_audit(engine, "claim", str(claim_id), "claim:stale", worker_id)
    if task_id is not None:
        for recipient in ("plane", "worker"):
            claim_change_notice(
                engine, "revoke", task_id=task_id, claim_id=claim_id,
                worker_id=worker_id, phase=phase, status="STALE",
                recipient_role=recipient,
                reason="stale takeover: worker stale by both liveness signals",
            )


def _holding_claim(engine: Engine, task_id: str, phase: str) -> dict[str, Any] | None:
    """A holding claim (DECLARED / EXECUTING) for the task + phase, if any."""
    return engine.fetchone(
        """SELECT claim_id, worker_id, phase, resource_tokens, status, reason
           FROM claims WHERE task_id = %s AND phase = %s AND status = ANY(%s)
           ORDER BY claim_id DESC LIMIT 1""",
        (task_id, phase, list(HOLDING_CLAIM_STATUSES)),
    )


# ---------------------------------------------------------------------------
# claim — the worker's DECLARE
# ---------------------------------------------------------------------------


def claim(
    engine: Engine,
    task_id: str,
    phase: str,
    resource_tokens: list[str] | None = None,
    reason: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Claim one phase of one task (worker-only). The DECLARE.

    Granted atomically (status DECLARED, awaiting the plane's ratify), or
    DENIED with a reason when a holding claim already covers the task +
    phase or the resource tokens overlap a holding claim on the same task.
    A refused DECLARE is recorded as a DENIED claim row. The claim's phase
    must be the task's current phase (ratify refuses any other phase).
    Contract: agent_id is mandatory (omitting it derives the caller as
    plane and require_role refuses); reason is required; resource_tokens
    are write-domain path tokens — empty/absent defaults to a task token
    (see below).
    Liveness atomic takeover (Phase 6): a holding claim whose worker is
    stale by BOTH liveness signals goes STALE and does not block a new
    claim — the plane may spawn a replacement for the dead worker. A live
    worker's claim still blocks.
    """
    use_actor(agent_id or "worker")
    require_role(engine, agent_id, "worker")
    # Node pause: no new claims on a paused node. Finishing-step
    # writes (submit_artifact / log_work) stay open for the wind-down.
    require_agent_not_paused(engine, agent_id, "claim")
    task = _task_or_raise(engine, task_id)
    require_not_parked(task)
    form = _form(engine, task["form_id"], task["form_version"])
    if phase not in _phase_names(form):
        raise ValueError(
            f"phase {phase!r} is not in form {task['form_id']!r}'s phases"
        )
    actor = _phase_actor(form, phase)
    if actor == "plane":
        raise ValueError(
            f"phase {phase!r} actor is {actor!r}, not 'worker' — phase "
            f"{phase!r} is not worker-claimable; intake/charter are "
            "plane-owned (gather requirement + context, charter) and the "
            "worker reads the prepared requirements only"
        )
    if phase != task["phase"]:
        raise ValueError(
            f"task {task_id!r} is at phase {task['phase']!r}, not {phase!r}; "
            "the plane moves the task to the phase first, via transition"
        )
    tokens = [str(t).strip() for t in (resource_tokens or []) if str(t).strip()]
    tokens_defaulted = False
    if not tokens:
        # Default token derived from the task identity (first-day fix,
        # 2026-12-17): an empty token list deadlocked a correct claim.
        # "task:<id>" carries no "/", so guard rule 4 ignores it and
        # rule 3 (the worktree) is the write domain; overlap checks
        # still serialise claims on the same task. Pass explicit
        # write-domain path tokens (e.g. ["src/feature/"]) to narrow
        # the domain under rule 4.
        tokens = [f"task:{task_id}"]
        tokens_defaulted = True
    if not (reason or "").strip():
        raise ValueError(
            "claim needs a reason (the evidence) — pass reason=<why this "
            "worker, this phase, now>"
        )
    worker_id = agent_id
    # Claim binding (design §2.5, item 3): a worker claims only the task it
    # declared at declare_role; a worker with no declared task_id claims
    # nothing. An unregistered caller (agent_id None) is refused by
    # require_role above — a claim always comes from a registered worker.
    declared = engine.fetchone(
        "SELECT task_id FROM agents WHERE agent_id = %s", (worker_id,)
    )
    declared_task = declared.get("task_id") if declared is not None else None
    if declared_task is None:
        raise ValueError(
            "this worker has not declared a task — declare_role with "
            "task_id first; a worker with no declared task_id claims nothing"
        )
    if declared_task != task_id:
        raise ValueError(
            f"this worker declared task {declared_task!r}, not {task_id!r} — "
            "a worker claims only the task it declared"
        )
    stale_after = _ladder_value(engine, "stale_after", 30)
    with engine.transaction():
        # Serialise concurrent DECLAREs for this task: the first claim wins.
        engine.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", (f"claim:{task_id}",)
        )
        denied_reason: str | None = None
        holding = _holding_claim(engine, task_id, phase)
        if holding is not None:
            if _worker_stale(engine, holding["worker_id"], stale_after):
                # Atomic takeover: the dead worker's claim goes STALE and
                # no longer blocks.
                _take_over_stale(engine, holding["claim_id"], holding["worker_id"], task_id, phase)
            else:
                denied_reason = (
                    f"claim {holding['claim_id']} by {holding['worker_id']} already "
                    f"holds task {task_id!r} phase {phase!r} ({holding['status']}) "
                    "— legal route: the plane releases or re-tokens it with "
                    f"release_claim(claim_id={holding['claim_id']}) / "
                    f"release_claim(claim_id={holding['claim_id']}, "
                    "resource_tokens=['<worktree path>/']), then claim again; "
                    "do not work around the guard or claim another phase"
                )
        if denied_reason is None:
            for other in engine.fetchall(
                """SELECT claim_id, worker_id, phase, resource_tokens FROM claims
                   WHERE task_id = %s AND status = ANY(%s)""",
                (task_id, list(HOLDING_CLAIM_STATUSES)),
            ):
                if _worker_stale(engine, other["worker_id"], stale_after):
                    _take_over_stale(engine, other["claim_id"], other["worker_id"], task_id, other.get("phase"))
                    continue
                # Path-prefix overlap (evidence.tokens_overlap): resource
                # tokens are path prefixes, so ["src/"] and ["src/a.py"]
                # overlap even though they are not equal strings.
                other_tokens = parse_json(other.get("resource_tokens")) or []
                overlap = tokens_overlap(tokens, other_tokens)
                if overlap:
                    denied_reason = (
                        f"resource tokens overlap claim {other['claim_id']}: "
                        f"{', '.join(overlap)}"
                    )
                    break
        if denied_reason is not None:
            row = engine.fetchone(
                """INSERT INTO claims (task_id, worker_id, phase, resource_tokens,
                                       status, reason, created_at)
                   VALUES (%s, %s, %s, %s, 'DENIED', %s, %s)
                   RETURNING claim_id, task_id, worker_id, phase, resource_tokens,
                             status, reason""",
                (task_id, worker_id, phase, json.dumps(tokens), denied_reason, now_epoch()),
            )
            assert row is not None
            touch_task(engine, task_id, worker_id or "worker")
            record_audit(engine, "claim", str(row["claim_id"]), "claim:denied",
                         worker_id or "worker")
            # Claim-change signal (B5): the worker has the synchronous
            # DENIED return; the plane is the seat that must react.
            claim_change_notice(
                engine, "denied", task_id=task_id, claim_id=row["claim_id"],
                worker_id=worker_id, phase=phase, status="DENIED",
                recipient_role="plane", resource_tokens=tokens,
                reason=denied_reason,
            )
            return _serialise({
                **row,
                "resource_tokens": parse_json(row.get("resource_tokens")),
                "resource_tokens_defaulted": tokens_defaulted,
                "granted": False,
            })
        row = engine.fetchone(
            """INSERT INTO claims (task_id, worker_id, phase, resource_tokens,
                                   status, reason, created_at)
               VALUES (%s, %s, %s, %s, 'DECLARED', %s, %s)
               RETURNING claim_id, task_id, worker_id, phase, resource_tokens,
                         status, reason""",
            (task_id, worker_id, phase, json.dumps(tokens), reason, now_epoch()),
        )
        assert row is not None
        touch_task(engine, task_id, worker_id or "worker")
        record_audit(engine, "claim", str(row["claim_id"]), "claim:granted",
                     worker_id or "worker")
        # Claim-change signals (B5): grant to the plane (it ratifies);
        # token_change to the plane when this worker's write-domain
        # tokens differ from its previous non-DENIED claim on the task.
        claim_change_notice(
            engine, "grant", task_id=task_id, claim_id=row["claim_id"],
            worker_id=worker_id, phase=phase, status="DECLARED",
            recipient_role="plane", resource_tokens=tokens,
        )
        previous = engine.fetchone(
            """SELECT resource_tokens FROM claims
               WHERE task_id = %s AND worker_id = %s AND claim_id <> %s
                 AND status <> 'DENIED'
               ORDER BY claim_id DESC LIMIT 1""",
            (task_id, worker_id, row["claim_id"]),
        )
        previous_tokens = (
            parse_json(previous.get("resource_tokens"))
            if previous is not None else None
        )
        if previous_tokens is not None and list(previous_tokens) != tokens:
            claim_change_notice(
                engine, "token_change", task_id=task_id,
                claim_id=row["claim_id"], worker_id=worker_id, phase=phase,
                status="DECLARED", recipient_role="plane",
                resource_tokens=tokens,
                previous_tokens=list(previous_tokens),
            )
        return _serialise({
            **row,
            "resource_tokens": parse_json(row.get("resource_tokens")),
            "resource_tokens_defaulted": tokens_defaulted,
            "granted": True,
        })


# ---------------------------------------------------------------------------
# submit_artifact
# ---------------------------------------------------------------------------


def _normalise_content_ref(
    engine: Engine, task: dict[str, Any], content_ref: str, agent_id: str | None
) -> str:
    """Normalise an artifact's content_ref so it resolves from another node
    (design §2.5, item 8 — task memory is advice only: if the memory points
    to a resource, the resource must be shared so it resolves elsewhere).

    The rule: an absolute path that exists on this node and is under the
    task's project repo (project_locations for the worker's node) is stored
    repo-relative — the repo path differs per node, the relative path does
    not. An absolute path that exists but is NOT under the repo is refused:
    it cannot resolve anywhere else. An absolute path that does not exist
    (a synthetic ref, e.g. /eval/plan.md) passes through unchanged, as do
    relative paths (already repo-relative by convention) and commit-list
    artifacts (SHAs resolve via git anywhere). When the worker's node or
    the repo location is unknown, nothing can be verified — the ref passes
    through unchanged.
    """
    ref = str(content_ref)
    if not os.path.isabs(ref):
        return ref
    if not os.path.exists(ref):
        return ref
    worker = None
    if agent_id is not None:
        worker = engine.fetchone(
            "SELECT node_id FROM agents WHERE agent_id = %s", (agent_id,)
        )
    node_id = worker.get("node_id") if worker is not None else None
    if node_id is None:
        return ref
    location = engine.fetchone(
        """SELECT repo FROM project_locations
           WHERE project_id = %s AND node_id = %s""",
        (task["project_id"], node_id),
    )
    repo = location.get("repo") if location is not None else None
    if not repo:
        return ref
    repo_abs = os.path.abspath(repo)
    ref_abs = os.path.abspath(ref)
    try:
        rel = os.path.relpath(ref_abs, repo_abs)
    except ValueError:
        raise ValueError(
            f"content_ref {ref!r} is not under the project repo {repo_abs!r} "
            "— it cannot resolve from another node"
        ) from None
    if rel.startswith(".." + os.sep) or rel == "..":
        raise ValueError(
            f"content_ref {ref!r} is not under the project repo {repo_abs!r} "
            "— it cannot resolve from another node"
        )
    return rel


def resolve_artifact_ref(
    engine: Engine, task_id: str, name: str, node_id: str | None = None
) -> str:
    """Resolve an artifact's content_ref to this node's absolute path.

    A repo-relative ref resolves against this node's repo for the task's
    project (project_locations); commit-list artifacts (SHAs) and
    absolute or synthetic refs are returned unchanged — SHAs resolve via
    git anywhere, and an absolute path that exists here is already usable.
    Raises when a repo-relative ref needs a repo location this node does
    not have. The ref is advice, not a guarantee: the caller still checks
    the file exists before trusting it.
    """
    row = engine.fetchone(
        """SELECT a.content_ref, t.project_id FROM artifacts a
           JOIN tasks t ON t.task_id = a.task_id
           WHERE a.task_id = %s AND a.name = %s
           ORDER BY a.artifact_id DESC LIMIT 1""",
        (task_id, name),
    )
    if row is None or not row.get("content_ref"):
        raise ValueError(f"no artifact {name!r} recorded for task {task_id!r}")
    ref = str(row["content_ref"])
    if name in COMMIT_LIST_ARTIFACTS:
        return ref
    if os.path.isabs(ref):
        return ref
    if node_id is not None:
        location = engine.fetchone(
            """SELECT repo FROM project_locations
               WHERE project_id = %s AND node_id = %s""",
            (row["project_id"], node_id),
        )
    else:
        location = engine.fetchone(
            """SELECT repo FROM project_locations
               WHERE project_id = %s ORDER BY node_id LIMIT 1""",
            (row["project_id"],),
        )
    repo = location.get("repo") if location is not None else None
    if not repo:
        raise ValueError(
            f"project {row['project_id']!r} has no repo location on node "
            f"{node_id!r}" if node_id is not None else
            f"project {row['project_id']!r} has no repo location on any node"
            " — the repo-relative ref cannot be resolved here"
        )
    return os.path.join(repo, ref)


def _artifact_budget_chars(engine: Engine, task: dict[str, Any]) -> int:
    """The size budget for this task's artifacts: charter line in
    task.goal wins, then project config row, then global, then the
    built-in default (pre-0029 DB with no config row)."""
    match = _CHARTER_BUDGET_RE.search(task.get("goal") or "")
    if match:
        budget = int(match.group(1))
        if budget > 0:
            return budget
    rows = engine.fetchall(
        """SELECT scope, config_value FROM config
           WHERE config_key = 'artifact_budget_chars'
             AND (scope = 'global' OR project_id = %s)
           ORDER BY scope""",
        (task["project_id"],),
    )
    value: Any = None
    for row in rows:  # global first, project overwrites
        value = parse_json(row.get("config_value"))
    try:
        budget = int(value) if value is not None else DEFAULT_ARTIFACT_BUDGET_CHARS
    except (TypeError, ValueError):
        return DEFAULT_ARTIFACT_BUDGET_CHARS
    return budget if budget > 0 else DEFAULT_ARTIFACT_BUDGET_CHARS


def _artifact_content_size(
    engine: Engine, task: dict[str, Any], name: str,
    content_ref: str, agent_id: str | None, budget: int,
) -> int | None:
    """Measured artifact size in chars, or None when unmeasurable.

    Inline document refs (newline in the ref, per the board's rule)
    measure as their own length. File refs stat when readable on this
    node — absolute as-is, repo-relative against the worker node's
    repo for the project (any node's repo as fallback). Commit lists
    are SHA arrays, not prose: unmeasured. A non-file ref longer than
    any plausible path is an inline document without newlines and
    measures as its length; a short unreadable ref is skipped.
    """
    if name in COMMIT_LIST_ARTIFACTS:
        return None
    ref = str(content_ref)
    if "\n" in ref:
        return len(ref)
    candidates: list[str] = []
    if os.path.isabs(ref):
        candidates.append(ref)
    else:
        node_id = None
        if agent_id is not None:
            worker = engine.fetchone(
                "SELECT node_id FROM agents WHERE agent_id = %s", (agent_id,)
            )
            node_id = worker.get("node_id") if worker is not None else None
        locations = engine.fetchall(
            """SELECT repo FROM project_locations WHERE project_id = %s
               ORDER BY (node_id = %s) DESC, node_id""",
            (task["project_id"], node_id),
        )
        candidates.extend(
            os.path.join(loc["repo"], ref) for loc in locations if loc.get("repo")
        )
        candidates.append(ref)
    for candidate in candidates:
        try:
            if os.path.isfile(candidate):
                with open(candidate, "r", encoding="utf-8", errors="replace") as handle:
                    return sum(
                        len(chunk)
                        for chunk in iter(lambda: handle.read(65536), "")
                    )
        except OSError:
            continue
    return len(ref) if len(ref) > budget else None


def _artifact_budget_warning(
    engine: Engine, task: dict[str, Any], name: str,
    content_ref: str, agent_id: str | None,
) -> dict[str, Any] | None:
    """Warning fields when the artifact exceeds its budget, else None.

    Never raises: the submission is already recorded when this runs,
    and a measuring failure must not turn a recorded submit into an
    error the worker retries against.
    """
    try:
        budget = _artifact_budget_chars(engine, task)
        size = _artifact_content_size(engine, task, name, content_ref, agent_id, budget)
    except Exception:
        return None
    if size is None or size <= budget:
        return None
    return {
        "artifact_size_chars": size,
        "artifact_budget_chars": budget,
        "warning": (
            f"artifact {name!r} is {size} chars, over the {budget}-char "
            "budget — trim to the point (verdict first, evidence by "
            "pointer, cut bullets that change no decision) and resubmit, "
            "or keep the size only when the evidence load genuinely "
            "requires it and say so in the artifact; the submission is "
            "recorded, not refused"
        ),
    }


def submit_artifact(
    engine: Engine,
    task_id: str,
    name: str,
    phase: str | None = None,
    content_ref: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Submit a document artifact for a phase (worker; plane on plane-actor phases).

    The artifact must be declared in the task's form; row-kind artifacts
    are recorded by their own tools, not here. The worker must hold a claim
    (DECLARED or EXECUTING) for the task + phase. Re-submitting updates
    the row (the latest content wins). Two earlier-phase exceptions for
    the worker holding the task's CURRENT-phase claim: a MISSING
    artifact may be backfilled (imported tasks resumed past a phase;
    commit lists are not imported), and an EXISTING report/evidence
    document (report-impl.md / report-test.md / evidence-api.md /
    manual-test-evidence*.md) may be superseded when a review finding
    targets its text. Plan/commit-list/plane-owned artifacts keep
    phase strictness. Backfill/supersede never flip the task to
    WAITING_FOR_REVIEW — only a current-phase close artifact does
    (fix closes with fix-commits, not with a corrected impl report).

    Document artifacts are inline only: content_ref is the full
    multiline document text, never a file path (commit lists stay
    JSON SHA arrays).

    Size budget (2026-12-21): an artifact over the configured
    artifact_budget_chars still records; the result carries a warning
    naming size vs budget with the trim instruction. Never a refusal —
    evidence-heavy artifacts may legitimately exceed.
    """
    use_actor(agent_id or "worker")
    task = _task_or_raise(engine, task_id)
    require_not_parked(task)
    form = _form(engine, task["form_id"], task["form_version"])
    by_name = {art.get("name"): art for art in form.get("artifacts") or []}
    art = by_name.get(name)
    if art is None:
        # Per-instruction manual-test evidence docs (manual-test-evidence-N.md,
        # N >= 1) are charter-driven siblings of the declared stem — the form
        # declares the family, the charter's instruction-count manifest line
        # fixes how many exist (see closeproof).
        from workflow_app.closeproof import EVIDENCE_DOC_STEM, evidence_doc_names
        # Accept the N=1 legacy name AND the -N siblings (a form may not
        # declare the family: bugfix v2 has no manual-test-evidence row).
        legacy_or_siblings = [f"{EVIDENCE_DOC_STEM}.md"] + [
            n for i in (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12) for n in evidence_doc_names(i)
        ]
        if name not in legacy_or_siblings:
            raise ValueError(
                f"artifact {name!r} is not declared in form {task['form_id']!r}'s "
                "artifacts[] — the tool validates against the task's form"
            )
        art = {"name": name, "kind": "document", "phase": "smoke-test", "required": False}
    if art.get("kind") == "row":
        tool = ROW_ARTIFACT_TOOLS.get(name, "its own tool")
        raise ValueError(
            f"artifact {name!r} is a row-kind artifact — it is recorded by "
            f"{tool}, not submit_artifact"
        )
    effective_phase = phase or art.get("phase")
    if effective_phase != art.get("phase"):
        raise ValueError(
            f"artifact {name!r} belongs to phase {art.get('phase')!r}, "
            f"not {effective_phase!r}"
        )
    phase_actor = _phase_actor(form, effective_phase)
    plane_owned = phase_actor == "plane"
    caller_role = require_role(engine, agent_id, "worker", "plane")
    if plane_owned:
        if caller_role != "plane":
            raise ValueError(
                f"phase {effective_phase!r} actor is 'plane' — workers do "
                "not submit the plane-owned intake/charter artifacts; read "
                "the prepared requirements only (get_task / get_artifact)"
            )
        if task["phase"] != effective_phase:
            raise ValueError(
                f"plane may submit artifact {name!r} for its current phase "
                f"{task['phase']!r} only, not {effective_phase!r} — the "
                "plane-owned intake/charter artifacts are prepared before "
                "the task moves on"
            )
    else:
        if caller_role != "worker":
            raise RoleError(
                f"role {caller_role!r} may not submit artifacts for "
                f"worker-actor phase {effective_phase!r} — only the claimed "
                "worker submits"
            )
        if phase_actor and phase_actor != "worker":
            raise ValueError(
                f"phase {effective_phase!r} actor is {phase_actor!r}, not "
                "'worker' — workers submit artifacts for worker-actor "
                "phases only; intake/charter belong to the plane"
            )
    if content_ref is None or not str(content_ref).strip():
        raise ValueError("submit_artifact needs inline content — example: submit_artifact(task_id='<task>', name='plan.md', content_ref='# Plan\\n<full document text>', agent_id='<your agent_id>')")
    if name in COMMIT_LIST_ARTIFACTS:
        try:
            shas = json.loads(content_ref)
        except (TypeError, ValueError):
            raise ValueError(
                f"artifact {name!r} takes a JSON array of commit SHAs as "
                "content_ref"
            ) from None
        if not isinstance(shas, list) or not all(
            isinstance(sha, str) and sha.strip() for sha in shas
        ):
            raise ValueError(
                f"artifact {name!r} takes a JSON array of commit SHAs as "
                "content_ref"
            )
    # Document artifacts are inline only (2026-12-24): a file-path
    # content_ref points at a local file (often the worktree, wiped at
    # delivery) and dies with it. Inline = multiline document text
    # stored in the DB. Commit lists above stay JSON SHA arrays.
    # Checked after the holding-claim check below would hide the route
    # behind a claim refusal, so path-like refs refuse here by name.
    elif "\n" not in str(content_ref):
        raise ValueError(
            f"document artifact {name!r} is inline only — content_ref "
            f"{str(content_ref)[:80]!r} looks like a file path / single "
            "line, not document text; a local file (worktree/.history) "
            "is wiped at delivery and cannot resolve on another node. "
            "Legal route: submit the full text inline — example: "
            f"submit_artifact(task_id={task_id!r}, name={name!r}, "
            "content_ref='# <title>\\n<full document text>', "
            "agent_id='<your agent_id>')")
    submission = "submit"
    if not plane_owned:
        holding = _holding_claim(engine, task_id, effective_phase)
        if holding is None or holding.get("worker_id") != agent_id:
            # Earlier-phase routes for the CURRENT-phase claim holder:
            # (a) Backfill (importer remediation, 2026-12-17): an imported
            # task resumed past a phase can be missing that phase's
            # required artifacts (commit lists are not imported), and no
            # one can claim the old phase to submit them.
            # (b) Supersede (2027-01-01): a review finding whose remedy is
            # corrected text in an EXISTING earlier report/evidence
            # document (report-impl.md during fix) was unclosable — the
            # artifact exists, so backfill refused, and no other route
            # was legal. Narrow whitelist only: plan/sdd (approved
            # spec), commit lists, and plane-owned docs keep strictness.
            phase_order = _phase_names(form)
            existing_artifact = engine.fetchone(
                "SELECT 1 AS ok FROM artifacts WHERE task_id = %s AND name = %s",
                (task_id, name),
            )
            current_holding = _holding_claim(engine, task_id, task["phase"])
            holds_current = (
                current_holding is not None
                and current_holding.get("worker_id") == agent_id
                and effective_phase in phase_order
                and task["phase"] in phase_order
            )
            earlier_or_same = holds_current and (
                phase_order.index(effective_phase)
                <= phase_order.index(task["phase"]))
            strictly_earlier = holds_current and (
                phase_order.index(effective_phase)
                < phase_order.index(task["phase"]))
            if existing_artifact is None and earlier_or_same:
                submission = "backfill"
            elif (
                existing_artifact is not None
                and strictly_earlier
                and _is_supersedable_artifact(name)
            ):
                submission = "supersede"
            else:
                raise ValueError(
                    f"no holding claim for task {task_id!r} phase "
                    f"{effective_phase!r} by this worker — claim the phase "
                    "first (legal earlier-phase routes for the worker "
                    "holding the task's current phase claim: backfill a "
                    "MISSING earlier-phase artifact, or supersede an "
                    "existing earlier report/evidence document — "
                    "report-impl.md / report-test.md / evidence-api.md / "
                    "manual-test-evidence*.md; plan, commit-list and "
                    "plane-owned artifacts keep phase strictness)"
                )
    previous_digest = None
    with engine.transaction():
        existing = engine.fetchone(
            """SELECT artifact_id, content_ref FROM artifacts
               WHERE task_id = %s AND name = %s
               ORDER BY artifact_id DESC LIMIT 1""",
            (task_id, name),
        )
        if submission == "supersede" and existing is None:
            # Row vanished between eligibility check and transaction:
            # this is a backfill, not a supersession of record.
            submission = "backfill"
        if submission == "supersede":
            previous_digest = hashlib.sha256(
                str(existing.get("content_ref") or "").encode("utf-8")
            ).hexdigest()
        if existing is None:
            row = engine.fetchone(
                """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   RETURNING artifact_id, task_id, name, phase, kind, required,
                             content_ref, created_at""",
                (task_id, name, effective_phase, art.get("kind"),
                 bool(art.get("required")), content_ref, now_epoch()),
            )
        else:
            engine.execute(
                """UPDATE artifacts SET phase = %s, kind = %s, required = %s,
                                  content_ref = %s
                   WHERE artifact_id = %s""",
                (effective_phase, art.get("kind"), bool(art.get("required")),
                 content_ref, existing["artifact_id"]),
            )
            row = engine.fetchone(
                """SELECT artifact_id, task_id, name, phase, kind, required,
                          content_ref, created_at
                   FROM artifacts WHERE artifact_id = %s""",
                (existing["artifact_id"],),
            )
        assert row is not None
        # Status guard (2027-01-01): backfill/supersede repair an
        # EARLIER phase's evidence — they are not the current phase's
        # close signal and must never flip WAITING_FOR_REVIEW (in fix
        # the required close set is empty, so a naive flip would fire
        # on the corrected impl report before the fix itself lands).
        # Only a current-phase close artifact flips: fix closes with
        # fix-commits, not with a superseded report-impl.md.
        if (
            submission == "submit"
            and effective_phase == task["phase"]
            and task.get("form_version", 0) >= 2
            and effective_phase in ("plan", "impl", "fix", "unit-test",
                                    "smoke-test")
        ):
            # RC2: the flip fires ONLY when the phase's
            # close proof is complete (closeproof = same set closecheck and
            # the fill seam check). A pre-campaign charter, or a partial
            # evidence set (one of N instructions), is NOT a close — the
            # task stays in its current status and the plane is not woken.
            from workflow_app import closeproof as _cp
            from workflow_app.plane import _recorded_form as _rf
            form_row = _rf(engine, task)
            raf = _cp.close_documents_ready(engine, task_id, form_row, task["phase"])
            if raf.get("ok"):
                moved = engine.execute(
                    "UPDATE tasks SET status='WAITING_FOR_REVIEW' WHERE task_id=%s "
                    "AND status <> 'WAITING_FOR_REVIEW'",
                    (task_id,))
                if moved:
                    # The real close signal for the plane: the phase's
                    # close artifact set is complete; verdict/adjudication
                    # is the plane's. Without this notice the phase-close
                    # is silent and the plane must poll tasks to discover
                    # WAITING_FOR_REVIEW.
                    emit_notice(engine, task_id, "plane",
                                "artifact_submitted_awaiting_review", {
                        "task_id": task_id,
                        "phase": effective_phase,
                        "artifact": name,
                        "status": "WAITING_FOR_REVIEW",
                        "instruction": "phase close set complete; verify "
                                       "evidence bodies (get_artifact), then "
                                       "request_review + record_review, or "
                                       "transition to route; see templates",
                    })
        actor_id = agent_id or ("plane" if plane_owned else "worker")
        if submission == "supersede" and task["status"] == "WAITING_FOR_REVIEW":
            # Already awaiting adjudication: status stays, but the
            # plane must re-verify the corrected evidence before it
            # adjudicates/transitions on the stale text. Distinct
            # notice type — this is NOT a phase-close signal.
            emit_notice(engine, task_id, "plane", "artifact_superseded", {
                "task_id": task_id,
                "phase": effective_phase,
                "current_phase": task["phase"],
                "artifact": name,
                "artifact_id": row["artifact_id"],
                "previous_sha256": previous_digest,
                "status": task["status"],
                "instruction": "earlier report/evidence artifact "
                               "superseded while WAITING_FOR_REVIEW; "
                               "re-verify the corrected body "
                               "(get_artifact) before adjudication or "
                               "transition; not a phase close",
            })
        touch_task(engine, task_id, actor_id)
        audit_action = (
            f"supersede:{name}:prev_sha256:{previous_digest}"
            if submission == "supersede"
            else f"backfill:{name}" if submission == "backfill"
            else f"submit:{name}")
        record_audit(engine, "artifact", str(row["artifact_id"]),
                     audit_action, actor_id)
    result = _serialise(row)
    result["submission"] = submission
    if submission == "supersede":
        result["superseded"] = True
        result["previous_sha256"] = previous_digest
    elif submission == "backfill":
        result["backfilled"] = True
    warning = _artifact_budget_warning(engine, task, name, content_ref, agent_id)
    if warning is not None:
        result.update(warning)
    return result


# ---------------------------------------------------------------------------
# log_work / send_inbox / ask_qa
# ---------------------------------------------------------------------------


def log_work(
    engine: Engine, task_id: str, entry: str, agent_id: str | None = None
) -> dict[str, Any]:
    """Append a worklog entry (worker-only).

    The worklog entry is the record itself (and the second liveness
    signal), so it is not also written to the audit trail. A worker may
    log before claiming — e.g. while reading the task — so no claim is
    required.
    """
    use_actor(agent_id or "worker")
    require_role(engine, agent_id, "worker")
    require_not_parked(_task_or_raise(engine, task_id))
    if not (entry or "").strip():
        raise ValueError("log_work needs a non-empty entry — example: log_work(task_id='<task>', entry='<what changed>', agent_id='<your agent_id>')")
    with engine.transaction():
        row = engine.fetchone(
            """INSERT INTO worklog (task_id, agent_id, entry, created_at)
               VALUES (%s, %s, %s, %s)
               RETURNING worklog_id, task_id, agent_id, entry, created_at""",
            (task_id, agent_id, entry, now_epoch()),
        )
        touch_task(engine, task_id, agent_id or "worker")
    assert row is not None
    return _serialise(row)


def send_inbox(
    engine: Engine,
    task_id: str,
    recipient_role: str,
    message_type: str,
    body: dict[str, Any] | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Send an inbox message (worker-only). The entry starts HELD.

    A plain message (no decision_id in the body) is acked directly from
    HELD by the addressed role (ack_decision below); the HELD -> RELEASED
    human release machine applies to gate-decision entries only
    (fill_decision, Phase 5). The inbox row is the record itself, so it is
    not also written to the audit trail.
    """
    use_actor(agent_id or "worker")
    require_role(engine, agent_id, "worker")
    require_not_parked(_task_or_raise(engine, task_id))
    if recipient_role not in ROLES:
        raise RoleError(
            f"unknown recipient role: {recipient_role!r} "
            f"(expected one of {', '.join(ROLES)})"
        )
    if not (message_type or "").strip():
        raise ValueError("send_inbox needs a message_type — example: send_inbox(task_id='<task>', recipient_role='plane', message_type='status', body={'text': '...'}, agent_id='<your agent_id>')")
    if body is not None and not isinstance(body, dict):
        raise ValueError("send_inbox body must be a JSON object — example: body={'text': '...'}")
    with engine.transaction():
        row = engine.fetchone(
            """INSERT INTO inbox (task_id, sender, recipient_role, message_type, body, status, created_at)
               VALUES (%s, %s, %s, %s, %s, 'HELD', %s)
               RETURNING inbox_id, task_id, sender, recipient_role, message_type,
                         body, status, created_at""",
            (task_id, agent_id, recipient_role, message_type, json.dumps(body or {}), now_epoch()),
        )
        touch_task(engine, task_id, agent_id or "worker")
    assert row is not None
    return _serialise({**row, "body": parse_json(row.get("body"))})


def ask_qa(
    engine: Engine, task_id: str, question: str, agent_id: str | None = None,
    slot_ref: str | None = None, human_trigger: str | None = None,
) -> dict[str, Any]:
    """Ask a question (worker + reviewer + plane on plane-owned phases). The entry starts OPEN, answer
    NULL, author = the asking agent (A-slot shape: author/filled_by).

    Decisiveness (v7.0.5): on a form-v1 task, surfacing a Qn to the
    human is refused unless worker + plane failed attempts are on
    record for the slot (resolve_slot) or a declared human trigger
    applies (human-only information). Form-v0 tasks are grandfathered.
    slot_ref names the Qn (e.g. "3" for Q3); without one the question
    text itself is the slot identity.
    """
    use_actor(agent_id or "worker")
    caller_role = require_role(engine, agent_id, "worker", "reviewer", "plane")
    task = _task_or_raise(engine, task_id)
    require_not_parked(task)
    plane_owned = caller_role == "plane"
    if plane_owned:
        form = _form(engine, task["form_id"], task["form_version"])
        actor = _phase_actor(form, task["phase"])
        if actor != "plane":
            raise ValueError(
                f"plane may ask_qa only on a plane-owned phase — phase "
                f"{task['phase']!r} actor is {actor!r}; the plane owns "
                "intake/charter requirement gathering"
            )
    if not (question or "").strip():
        raise ValueError("ask_qa needs a non-empty question — example: ask_qa(task_id='<task>', question='<question>', agent_id='<your agent_id>', slot_ref='Q1')")
    if not plane_owned:
        from workflow_app.decisiveness import check_escalation

        check_escalation(engine, task, "Q", slot_ref or question.strip(),
                         human_trigger)
    with engine.transaction():
        row = engine.fetchone(
            """INSERT INTO qa (task_id, question, answer, status, phase,
                               author, created_at)
               VALUES (%s, %s, NULL, 'OPEN', %s, %s, %s)
               RETURNING qa_id, task_id, question, answer, status, phase,
                         author, filled_by, created_at""",
            (task_id, question, task.get("phase"), agent_id, now_epoch()),
        )
        touch_task(engine, task_id, agent_id or "worker")
    assert row is not None
    return _serialise(row)


SEVERITY_FAIL = {"blocker", "major"}
ARTIFACT_DECISION_MODELS = {
    "plan.md": "completeness, falsifiable criteria, scope/exclusions",
    "impl-commits": "scope vs charter, root cause/repro or waiver Fn",
    "fix-commits": "finding addressed, no adjacent drift",
    "TEST_-commits": "diff-based tests, evidence tail",
    "test-commits": "diff-based tests, evidence tail",
    "review.md": "severity auto-verdict, Fn author!=filler",
    "manual-testing.md": "smoke evidence or known-shortage waiver Fn",
    "brief-impl.md": "goal, scope, criteria, risk line",
}

def derive_review_verdict(findings):
    """Severity auto-verdict: BLOCKER/MAJOR open -> FAIL; only
    MINOR/LOW/INFO -> PASS with Fn; contested/waiver Fn must be filled
    (filled_by settler) before PASS; missing evidence w/o waiver = MAJOR."""
    reasons=[]
    for f in findings or []:
        sev=str(f.get("severity","info")).lower()
        if f.get("contested") and not f.get("filled_by"):
            reasons.append("contested Fn unfilled")
        elif f.get("waiver") and not f.get("filled_by"):
            reasons.append("known-shortage waiver Fn unfilled")
        elif sev in SEVERITY_FAIL and not f.get("filled_by"):
            reasons.append(f"open {sev} finding")
    return ("FAIL", reasons) if reasons else ("PASS", ["no open blocker/major"])

# ---------------------------------------------------------------------------
# record_review
# ---------------------------------------------------------------------------


def record_review(
    engine: Engine,
    review_id: int,
    verdict: str,
    findings: list[dict[str, Any]] | None = None,
    agent_id: str | None = None,
    run_id: str | None = None,
    base_commit: str | None = None,
    head_commit: str | None = None,
) -> dict[str, Any]:
    """Record review-subagent verdict (plane-called, provenance run_id).

    The slot is reserved by request_review (plane) or a human spawn;
    the verdict is recorded once, by a reviewer-role agent. Refusals:
    a worker/plane recording (wrong seat — spawn/declare a reviewer);
    a slot bound to a different reviewer agent; author conflict — the
    recorder authored a claim on the reviewed phase (any claim status
    except DENIED/STALE: the phase author never reviews its own work),
    or authored the slot itself. Findings are Fn A-slots authored by
    the reviewer: each finding is stamped author=<reviewer agent>,
    filled_by=<its verdict filler or NULL> — the author never fills
    its own Fn (resolve_slot / board enforce the fill side; the human
    override always fills, audited). The plane is notified
    (notice_type "review_recorded", naming the recorder).
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    if verdict not in REVIEW_VERDICTS:
        raise ValueError(
            f"verdict must be one of {', '.join(REVIEW_VERDICTS)}, got {verdict!r}"
        )
    findings = findings if findings is not None else []
    if not isinstance(findings, list) or not all(
        isinstance(finding, dict) for finding in findings
    ):
        raise ValueError("findings must be a list of objects — example: findings=[{'severity': 'major', 'text': '...'}], or [] for none")
    review = engine.fetchone(
        """SELECT review_id, task_id, phase, reviewer, verdict, findings,
                  author, filled_by, base_commit, head_commit, step_id, run_id
           FROM reviews WHERE review_id = %s""",
        (review_id,),
    )
    if review is None:
        raise ValueError(f"no such review slot: {review_id} — review_id is the integer id from request_review, e.g. record_review(review_id=42, verdict='PASS', agent_id='<your agent_id>')")
    require_not_parked(_task_or_raise(engine, review["task_id"]))
    if review.get("verdict") is not None:
        raise ValueError(
            f"review {review_id} already recorded a verdict "
            f"({review['verdict']!r}); a review is recorded once"
        )
    task_row = _task_or_raise(engine, review["task_id"])
    base_commit = base_commit or review.get("base_commit")
    head_commit = head_commit or review.get("head_commit")
    if task_row.get("form_version",0) >= 2 and not (base_commit and head_commit):
        raise ValueError("review-subagent verdict needs diff anchor base_commit/head_commit — request_review(..., base_commit='<base>', head_commit='<head>') or record_review(..., base_commit=..., head_commit=..., run_id='<run>')")
    if task_row.get("form_version",0) >= 2 and not run_id:
        raise ValueError("review-subagent verdict needs run_id provenance — record_review(review_id=..., verdict=..., run_id='<subagent run>', agent_id='<plane>')")
    derived, reasons = derive_review_verdict(findings)
    if verdict == "PASS" and derived == "FAIL":
        raise ValueError(
            f"severity auto-verdict is {derived} ({'; '.join(reasons)}); "
            f"recorded verdict {verdict!r} refused — fix findings, contest "
            "severity via Fn (filled_by settler), or record the derived verdict")
    stamped = [
        {**finding,
         "author": finding.get("author") or (f"review-subagent:{run_id}" if run_id else agent_id),
         "filled_by": finding.get("filled_by")}
        for finding in findings
    ]
    with engine.transaction():
        engine.execute(
            """UPDATE reviews SET verdict = %s, findings = %s,
                   reviewer = COALESCE(reviewer, %s), filled_by = %s,
                   run_id = %s, parent_plane = %s, base_commit = %s, head_commit = %s
               WHERE review_id = %s""",
            (verdict, json.dumps(stamped), f"review-subagent:{run_id}" if run_id else agent_id, agent_id, run_id, agent_id, base_commit, head_commit, review_id),
        )
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
               VALUES (%s, 'plane', 'review_recorded', %s, %s)""",
            (review["task_id"], json.dumps({
                "task_id": review["task_id"], "phase": review["phase"],
                "review_id": review_id, "verdict": verdict,
                "recorder": agent_id, "run_id": run_id, "actor":"review-subagent",
            }), now_epoch()),
        )
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
               VALUES (%s, 'worker', 'review_recorded', %s, %s)""",
            (review["task_id"], json.dumps({"task_id":review["task_id"],"phase":review["phase"],"review_id":review_id,"verdict":verdict,"run_id":run_id,"findings":stamped}), now_epoch()))
        # Verdict = adjudication: the task returns to its phase-declared
        # work status (no-op when the review phase itself declares
        # WAITING_FOR_REVIEW — leaving transition remains the move there).
        adjudicated_status_update(engine, review["task_id"],
                                  agent_id or "plane", via="review")
        touch_task(engine, review["task_id"], agent_id or "plane")
        record_audit(engine, "review", str(review_id), f"record:{verdict}",
                     agent_id or "plane")
    row = engine.fetchone(
        """SELECT review_id, task_id, phase, reviewer, verdict, findings,
                  author, filled_by, created_at
           FROM reviews WHERE review_id = %s""",
        (review_id,),
    )
    assert row is not None
    return _serialise({**row, "findings": parse_json(row.get("findings"))})


# ---------------------------------------------------------------------------
# heartbeat / liveness
# ---------------------------------------------------------------------------


def heartbeat(engine: Engine, agent_id: str | None = None,
              held: bool | None = None, handoff: str | None = None,
              successor_note: str | None = None,
              eta_seconds: int | None = None,
              awaiting: str | None = None) -> dict[str, Any]:
    """Record a heartbeat (any registered agent).

    Updates last_heartbeat to now. An unregistered agent must register
    first (register_agent) — a heartbeat without a registration is refused.

    Node pause: the response carries node_paused, so the poll an agent
    already makes is how it learns to wind down. held=True reports the
    wind-down done (agents.held_at); held=False clears the report.
    Resume clears held reports node-wide (pause.set_node_paused).
    """
    use_actor(agent_id or "worker")
    if agent_id is None:
        raise ValueError("heartbeat needs an agent_id (register first) — example: heartbeat(agent_id='<your agent_id from declare_role>')")
    agent = engine.fetchone(
        "SELECT agent_id, role, task_id, node_id FROM agents WHERE agent_id = %s",
        (agent_id,),
    )
    if agent is None:
        raise ValueError(
            f"no such agent: {agent_id!r} (register via register_agent first)"
        )
    now = now_epoch()
    if eta_seconds is not None:
        from workflow_app.wake import ETA_MAX_SECONDS
        if eta_seconds < 0 or eta_seconds > ETA_MAX_SECONDS:
            raise ValueError(
                f"eta_seconds must be 0..{ETA_MAX_SECONDS} "
                "(0 clears the ETA wake point)")
        if eta_seconds == 0:
            engine.execute(
                "UPDATE agents SET wake_eta_at = NULL, "
                "wake_awaiting = NULL, wake_eta_set_at = NULL "
                "WHERE agent_id = %s", (agent_id,))
        else:
            engine.execute(
                "UPDATE agents SET wake_eta_at = %s, wake_awaiting = %s, "
                "wake_eta_set_at = %s WHERE agent_id = %s",
                (now + int(eta_seconds), (awaiting or "").strip() or None,
                 now, agent_id))
    if held is None:
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
            (now, agent_id),
        )
    elif held:
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s, held_at = %s "
            "WHERE agent_id = %s",
            (now, now, agent_id),
        )
    else:
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s, held_at = NULL "
            "WHERE agent_id = %s",
            (now, agent_id),
        )
    row = engine.fetchone(
        """SELECT agent_id, role, task_id, node_id, last_heartbeat, held_at,
                  wake_eta_at, wake_awaiting
           FROM agents WHERE agent_id = %s""",
        (agent_id,),
    )
    assert row is not None
    state = node_pause_state(engine, row.get("node_id"))
    if held and (handoff or successor_note):
        # Shutdown sequence: handoff (+ plane successor note) recorded,
        # node pause flag set, agent removes itself from registry.
        # Cron clearing is agent-side before this call (template).
        from workflow_app.pause import set_node_paused
        body = {"agent_id": agent_id, "role": row.get("role"), "task_id": row.get("task_id"),
                "handoff": handoff, "successor_note": successor_note if row.get("role")=="plane" else None}
        with engine.transaction():
            engine.execute("""INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
                              VALUES (%s,'plane','agent_shutdown',%s,%s)""",
                           (row.get("task_id"), json.dumps(body), now))
            if row.get("task_id"):
                engine.execute("INSERT INTO worklog (task_id, agent_id, entry, created_at) VALUES (%s,%s,%s,%s)",
                               (row["task_id"], agent_id, f"SHUTDOWN HANDOFF: {handoff or ''} {successor_note or ''}".strip(), now))
            if row.get("node_id"):
                set_node_paused(engine, row["node_id"], True, agent_id)
            engine.execute("DELETE FROM agents WHERE agent_id=%s", (agent_id,))
        return {**_serialise(row), "node_paused": True, "shutdown": True, "registry_removed": True,
                "handoff_recorded": True, "successor_note_recorded": bool(successor_note and row.get("role")=="plane")}
    return {**_serialise(row), "node_paused": state["paused"],
            "paused_at": state["paused_at"], "paused_by": state["paused_by"]}


def liveness(
    engine: Engine,
    agent_id: str | None = None,
    task_id: str | None = None,
    caller_id: str | None = None,
) -> dict[str, Any]:
    """Check an agent's liveness (plane + worker).

    Live = heartbeat or worklog within stale_after (ladder.stale_after,
    default 30 minutes), or the local harness process is still alive.
    Give an agent_id for one agent, a task_id for the agents on a task,
    or neither for the caller itself. Phase 6 builds the watcher that
    acts on this; Phase 4 ships the read side.
    """
    require_role(engine, caller_id, "plane", "worker")
    stale_after = _ladder_value(engine, "stale_after", 30)
    if agent_id is not None:
        agents = engine.fetchall(
            """SELECT agent_id, role, task_id, pid, harness,
                      last_heartbeat, node_id FROM agents
               WHERE agent_id = %s""",
            (agent_id,),
        )
        if not agents:
            raise ValueError(f"no such agent: {agent_id!r}")
    elif task_id is not None:
        _task_or_raise(engine, task_id)
        agents = engine.fetchall(
            """SELECT agent_id, role, task_id, pid, harness,
                      last_heartbeat, node_id FROM agents
               WHERE task_id = %s ORDER BY agent_id""",
            (task_id,),
        )
    elif caller_id is not None:
        agents = engine.fetchall(
            """SELECT agent_id, role, task_id, pid, harness,
                      last_heartbeat, node_id FROM agents
               WHERE agent_id = %s""",
            (caller_id,),
        )
        if not agents:
            raise ValueError(
                f"no such agent: {caller_id!r} (register via register_agent first)"
            )
    else:
        raise ValueError(
            "liveness needs an agent_id, a task_id, or a caller (agent_id) — example: liveness(task_id='<task>')"
        )
    out: list[dict[str, Any]] = []
    now = now_epoch()
    caller_node = None
    if caller_id is not None:
        caller = engine.fetchone(
            "SELECT node_id FROM agents WHERE agent_id = %s", (caller_id,)
        )
        if caller is not None:
            caller_node = caller.get("node_id")
    for agent in agents:
        hb_minutes = (
            (now - agent["last_heartbeat"]) / 60
            if agent.get("last_heartbeat") is not None else None
        )
        wl = engine.fetchone(
            "SELECT MAX(created_at) AS at FROM worklog WHERE agent_id = %s",
            (agent["agent_id"],),
        )
        wl_minutes = (
            (now - wl["at"]) / 60
            if wl is not None and wl.get("at") is not None else None
        )
        live = agent_live(
            agent,
            now=now,
            stale_after=stale_after,
            worklog_at=wl["at"] if wl is not None else None,
            local_node_id=caller_node,
        )
        pid_dead = False
        if caller_node is not None and agent.get("pid") is not None:
            row_node = agent.get("node_id")
            local_row = row_node is None or str(row_node) == str(caller_node)
            if local_row:
                try:
                    pid_dead = not pid_alive(int(agent["pid"]))
                except (TypeError, ValueError):
                    pid_dead = True
        out.append({
            "agent_id": agent["agent_id"],
            "role": agent["role"],
            "task_id": agent["task_id"],
            "last_heartbeat": (
                epoch_to_iso(agent["last_heartbeat"])
                if agent.get("last_heartbeat") is not None else None
            ),
            "heartbeat_age_minutes": hb_minutes,
            "last_worklog_at": (
                epoch_to_iso(wl["at"]) if wl is not None and wl.get("at") is not None else None
            ),
            "worklog_age_minutes": wl_minutes,
            "live": live, "pid_dead": pid_dead,
        })
    return {"stale_after_minutes": stale_after, "agents": out}


# ---------------------------------------------------------------------------
# ack_decision
# ---------------------------------------------------------------------------


def ack_decision(
    engine: Engine, inbox_id: int, agent_id: str | None = None
) -> dict[str, Any]:
    """Acknowledge an inbox entry addressed to your role — it becomes CONSUMED.

    Generalised in fix round 4 (day report §3b.1): the addressed role acks
    its own rows. Previously worker-only, so plane-addressed rows (worker
    escalations, starting HELD) could never be released or consumed and
    every fresh plane boot re-read the whole history. Acking another
    role's row is refused. Pass your declared agent_id — an unregistered
    caller derives as the plane.

    Two row kinds:
    - Gate-decision rows (body carries decision_id) keep the release
      machine unchanged: HELD (filled) -> RELEASED (human's explicit
      Submit / confirmation, fill_decision) -> CONSUMED (this ack, which
      also consumes the decision). Acking a HELD decision entry is
      refused; a parked task refuses the ack as before.
    - Plain message rows (no decision_id, e.g. a worker escalation to the
      plane) ack directly from HELD or RELEASED — the human release
      machine was never meant for agent mail. Acking a plain row about a
      parked task is allowed (it is how the plane learns), but it does
      not touch/resume the task: ack is inbox hygiene, not a human touch.
    Already-CONSUMED is refused either way.
    """
    caller_role = require_role(engine, agent_id, *ROLES)
    actor = agent_id or caller_role
    use_actor(actor)
    row = engine.fetchone(
        """SELECT inbox_id, task_id, sender, recipient_role, message_type, body,
                  status, created_at
           FROM inbox WHERE inbox_id = %s""",
        (inbox_id,),
    )
    if row is None:
        raise ValueError(f"no such inbox entry: {inbox_id}")
    if row["recipient_role"] != caller_role:
        raise ValueError(
            f"inbox entry {inbox_id} is addressed to {row['recipient_role']!r}, "
            f"not to {caller_role!r} — only the addressed role may ack it"
        )
    if row["status"] == "CONSUMED":
        raise ValueError(f"inbox entry {inbox_id} is already CONSUMED")
    if row["status"] not in ("HELD", "RELEASED"):
        raise ValueError(f"inbox entry {inbox_id} has unknown status {row['status']!r}")
    body = parse_json(row.get("body")) or {}
    decision_id = body.get("decision_id") if isinstance(body, dict) else None
    task = _task_or_raise(engine, row["task_id"])
    if decision_id is not None:
        if row["status"] == "HELD":
            raise ValueError(
                f"inbox entry {inbox_id} is HELD, not RELEASED — the gate "
                "decision has not been released yet (human Submit / "
                "fill_decision release first)"
            )
        require_not_parked(task)
    with engine.transaction():
        engine.execute(
            "UPDATE inbox SET status = 'CONSUMED' WHERE inbox_id = %s", (inbox_id,)
        )
        if decision_id is not None:
            # The release machine, completed: acking a gate-decision entry
            # also consumes the decision itself (HELD -> RELEASED ->
            # CONSUMED, Phase 5).
            engine.execute(
                """UPDATE decisions SET status = 'CONSUMED'
                   WHERE decision_id = %s AND status = 'RELEASED'""",
                (decision_id,),
            )
        # Touch = real action stamps last_action_at — except a plain ack
        # on a parked task, where touch_task would resume it: acking an
        # escalation must not unpark what the human parked.
        if decision_id is not None or task.get("status") != PARKED_STATUS:
            touch_task(engine, row["task_id"], actor)
        record_audit(engine, "inbox", str(inbox_id), "ack:consumed", actor)
    updated = engine.fetchone(
        """SELECT inbox_id, task_id, sender, recipient_role, message_type, body,
                  status, created_at
           FROM inbox WHERE inbox_id = %s""",
        (inbox_id,),
    )
    assert updated is not None
    return _serialise({**updated, "body": parse_json(updated.get("body"))})


# ---------------------------------------------------------------------------
# ack_notice
# ---------------------------------------------------------------------------


def ack_notice(
    engine: Engine,
    notice_id: int | None = None,
    notice_type: str | None = None,
    before: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Acknowledge notice(s) addressed to your role — they leave pending.

    Mirrors ack_decision for the notices table (2026-12-21): get_notices
    is read-only and only spawn notices were ever consumed (by the
    adapter), so every review_recorded / review_requested / migration
    diff notice stayed pending forever and every scheduled wake passed
    the wake-gate. Ack what you acted on; pending again means unacked.

    Single form: notice_id. Bulk form: notice_type and/or before (ISO
    timestamp, created_at < before) — clears e.g. the migration-era
    diff backlog in one call. Bulk requires at least one filter, so an
    unfiltered call cannot silently ack everything. Only notices
    addressed to the caller's role are touched. Spawn notices are
    refused (single) / excluded (bulk): they are work orders the
    adapter consumes, not notifications. Already-acked single is
    refused, mirroring ack_decision's already-CONSUMED.
    """
    from workflow_app.tools import _parse_since

    caller_role = require_role(engine, agent_id, *ROLES)
    actor = agent_id or caller_role
    use_actor(actor)
    if notice_id is not None and (notice_type is not None or before is not None):
        raise ValueError(
            "ack_notice takes notice_id (single) or notice_type/before "
            "(bulk), not both")
    if notice_id is not None:
        row = engine.fetchone(
            """SELECT notice_id, task_id, recipient_role, notice_type,
                      is_pending, created_at
               FROM notices WHERE notice_id = %s""",
            (notice_id,),
        )
        if row is None:
            raise ValueError(f"no such notice: {notice_id}")
        if row["recipient_role"] != caller_role:
            raise ValueError(
                f"notice {notice_id} is addressed to "
                f"{row['recipient_role']!r}, not to {caller_role!r} — "
                "only the addressed role may ack it")
        if row["notice_type"] == "spawn":
            raise ValueError(
                f"notice {notice_id} is a spawn notice — a work order "
                "the adapter consumes, not a notification to ack")
        if not row["is_pending"]:
            raise ValueError(f"notice {notice_id} is already acked")
        with engine.transaction():
            engine.execute(
                "UPDATE notices SET is_pending = false WHERE notice_id = %s",
                (notice_id,),
            )
            record_audit(engine, "notices", str(notice_id), "ack:consumed", actor)
        return {"acked": 1, "notice_ids": [notice_id], "recipient_role": caller_role}
    if notice_type is None and before is None:
        raise ValueError(
            "ack_notice bulk form needs notice_type and/or before — "
            "refusing an unfiltered ack of every pending notice")
    if notice_type == "spawn":
        raise ValueError(
            "spawn notices are work orders the adapter consumes, "
            "not notifications to ack")
    where = ["is_pending", "recipient_role = %s", "notice_type <> 'spawn'"]
    params: list[Any] = [caller_role]
    if notice_type is not None:
        where.append("notice_type = %s")
        params.append(notice_type)
    before_epoch = _parse_since(before)
    if before_epoch is not None:
        where.append("created_at < %s")
        params.append(before_epoch)
    with engine.transaction():
        rows = engine.fetchall(
            f"SELECT notice_id FROM notices WHERE {' AND '.join(where)} "
            "ORDER BY notice_id FOR UPDATE",
            params,
        )
        ids = [row["notice_id"] for row in rows]
        if ids:
            engine.execute(
                f"UPDATE notices SET is_pending = false "
                f"WHERE {' AND '.join(where)}",
                params,
            )
            record_audit(
                engine, "notices", ",".join(str(i) for i in ids),
                "ack:bulk-consumed", actor)
    return {"acked": len(ids), "notice_ids": ids, "recipient_role": caller_role}
