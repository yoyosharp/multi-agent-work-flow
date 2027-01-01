"""Plane tools — the plane decides, the tool executes (design §4).

Phase 3 ships: create_task, update_task, load_config, spawn (rules half),
ratify (mechanical half), request_review, prepare_delivery. Decision #14
(status derived from phase) finishes transition; decision #15 (the app
never executes project commands) finishes closecheck and ratify's
gate-command / diff checks.

Decision #14 — status derived from phase (user, 2026-12-09): the status
is derived from the phase by a per-form mapping, declared in the form row
(each phase entry carries a "status"). transition validates the phase move
against the form's phases[] order, sets the phase, and sets the status to
that phase's declared status. The transition table stays the validation
layer: the status sequence implied by the phase moves must be a legal path
through the table. The table's gate names are aligned to the form
registry's ("charter" -> "charter-gate", "impl-close" -> "section-3-1").
When the phase moves, the previous phase's holding claims are RELEASED —
the worker's tokens are released and the task is ready for its next phase
(use case 2's "release a claim"; there is no separate release tool in the
decided tool list, so the release rides on the phase move).

Decision #15 — the app never executes project commands (user, 2026-12-09):
the agent runs the gate command in the project's worktree and submits the
verbatim output, the diff, and the excerpts as evidence; the app verifies
the evidence mechanically (workflow_app.evidence) and never runs project
code. closecheck verifies the submitted evidence and stores it as a
"close-evidence" artifact; ratify re-verifies the previous phase's stored
close-evidence for its gate-command / diff checks. The truth of the
evidence is attested by the agent and judged by the plane / reviewer.

Role enforcement: every tool here is plane-only (require_role). The caller
passes its agent_id (from declare_role); an unregistered caller counts as
the plane (unclaimed = plane), as in roles.require_role.

Claim status vocabulary (design §3.1, token lifecycle):
DECLARED = the worker's DECLARE was accepted, awaiting the plane's ratify;
EXECUTING = ratified / granted; DENIED = ratify refused (with reason);
RELEASED / STALE / CHALLENGED / REVOKED = the post-EXECUTING states.
claim() (Phase 4) creates the DECLARED row; ratify() moves it to EXECUTING
or DENIED. The word GRANTED in the design is claim()'s answer to the
DECLARE (the claim is accepted), not the token grant — the grant is ratify().

Spawn split (Layer 2 Q1: the app owns the shared rules, the adapter owns
the mechanics): Phase 3 implements the rules half — validation, the
no-fix-worker rule, the duplicate-spawn block — and records the spawn as a
notice (notice_type "spawn") for the worker role, which the harness adapter
(Phase 7) consumes to spawn the process. The session itself is recorded
when the spawned agent registers (register_agent, Phase 2).

Artifact convention (implementation choice inside the decided contract):
the artifacts table's content_ref holds a JSON array of commit SHAs for the
"impl-commits" and "TEST_-commits" artifacts (submitted by the worker via
submit_artifact, Phase 4). prepare_delivery computes the cherry-pick list
from those rows — the list comes from DB state, as the design requires.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from workflow_app import __version__
from workflow_app.assembly import _effective_config
from workflow_app.audit import record_audit
from workflow_app.db import Engine, now_epoch, parse_json, parse_json_fields, use_actor
from workflow_app.stale import require_not_parked, touch_task
from workflow_app.evidence import verify_close_evidence
from workflow_app.human import defer_covered
from workflow_app.notices import claim_change_notice
from workflow_app.pause import require_agent_not_paused, require_not_paused
from workflow_app.project_notes import (
    MAX_PROJECT_NOTES_CHARS,
    PROJECT_NOTES_KEY,
    normalize_project_notes,
    project_notes_chars,
)
from workflow_app.roles import ROLES, RoleError, agent_live, require_role

# Row-kind artifacts (form artifacts[] kind "row") and the table that holds
# each one. These are the only three row-kind names in the three seed forms.
ROW_ARTIFACT_TABLES = {
    "qa.md": "qa",
    "review.md": "reviews",
    "manual-testing.md": "decisions",
}

# Statuses in which a claim counts as holding the task (for the
# no-fix-worker rule and the duplicate-spawn block).
HOLDING_CLAIM_STATUSES = ("DECLARED", "EXECUTING")

def _slugify(text: str) -> str:
    """Lowercase, non-alphanumerics to '-', collapsed, at most 40 chars."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:40].rstrip("-") or "task"


def _generate_task_id(engine: Engine, goal: str) -> str:
    """Date-prefixed slug from the goal, with a numeric suffix on conflict."""
    base = f"{date.today().isoformat()}-{_slugify(goal)}"
    candidate = base
    suffix = 2
    while engine.fetchone("SELECT 1 AS ok FROM tasks WHERE task_id = %s", (candidate,)):
        candidate = f"{base}-{suffix}"
        suffix += 1
        if suffix > 100:
            raise ValueError(f"cannot generate a free task id for goal {goal!r}")
    return candidate


def _latest_form(engine: Engine, form_id: str) -> dict[str, Any]:
    """The registry's latest version of a form, or raise."""
    row = engine.fetchone(
        """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                  charter_requirements, done_criteria, carve_outs
           FROM forms WHERE form_id = %s ORDER BY form_version DESC LIMIT 1""",
        (form_id,),
    )
    if row is None:
        raise ValueError(f"no such form: {form_id!r} — form_id is one of list_forms() (feature/bugfix/snippet-review), e.g. create_task(form_id='feature', goal='<charter>', project_id='<project>')")
    # The form's JSON columns are stored as TEXT (design §3.1): parse them
    # back into lists / objects at the fetch site.
    return parse_json_fields(
        row, "phases", "gates", "artifacts", "charter_requirements",
        "done_criteria", "carve_outs",
    )


def _phase_entry(form: dict[str, Any], phase: str) -> dict[str, Any] | None:
    for entry in form.get("phases") or []:
        if entry.get("phase") == phase:
            return entry
    return None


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


def _task_or_raise(engine: Engine, task_id: str) -> dict[str, Any]:
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal
           FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r}")
    return task


def _check_plane_scope(engine: Engine, agent_id: str | None, task: dict[str, Any]) -> None:
    """Enforce plane project scoping + the node lock (design §2.5, item 4).

    A declared plane manages only tasks in the project it claimed, and
    only claimed tasks locked to its own node. An unregistered caller
    (agent_id None, or no agents row) is NOT scoped — it is the board /
    human operator, and its actions are explicit human actions, one per
    Submit. A registered non-plane caller never reaches here (require_role
    already refused it). A plane that has not claimed a project (project_id
    NULL) manages nothing until it declares with project_id.
    """
    if agent_id is None:
        return
    row = engine.fetchone(
        "SELECT role, project_id, node_id FROM agents WHERE agent_id = %s",
        (agent_id,),
    )
    if row is None or row["role"] != "plane":
        return
    claimed = row.get("project_id")
    if claimed is None:
        raise RoleError(
            "this plane has not claimed a project — declare_role with "
            "project_id first"
        )
    if task["project_id"] != claimed:
        raise RoleError(
            f"task {task['task_id']!r} belongs to project {task['project_id']!r}, "
            f"not the plane's claimed project {claimed!r}"
        )
    # Node lock: a claimed task is locked to the node it was claimed on
    # (the holding claim's worker's node). The check applies only when
    # both nodes are known; an unclaimed task has no lock.
    plane_node = row.get("node_id")
    if plane_node is None:
        return
    holding = engine.fetchone(
        """SELECT worker_id FROM claims WHERE task_id = %s AND phase = %s
           AND status = ANY(%s) ORDER BY claim_id DESC LIMIT 1""",
        (task["task_id"], task["phase"], list(HOLDING_CLAIM_STATUSES)),
    )
    if holding is None:
        return
    worker = engine.fetchone(
        "SELECT node_id FROM agents WHERE agent_id = %s", (holding["worker_id"],)
    )
    worker_node = worker.get("node_id") if worker is not None else None
    if worker_node is not None and worker_node != plane_node:
        raise RoleError(
            f"task {task['task_id']!r} is claimed on node {worker_node!r}, not "
            f"this plane's node {plane_node!r} — a plane does not manage a "
            "task whose worker is on another node"
        )


def _check_plane_scope_project(
    engine: Engine, agent_id: str | None, project_id: str
) -> None:
    """The create_task half of _check_plane_scope: the plane creates tasks
    only in the project it claimed."""
    if agent_id is None:
        return
    row = engine.fetchone(
        "SELECT role, project_id FROM agents WHERE agent_id = %s", (agent_id,)
    )
    if row is None or row["role"] != "plane":
        return
    claimed = row.get("project_id")
    if claimed is None:
        raise RoleError(
            "this plane has not claimed a project — declare_role with "
            "project_id first"
        )
    if project_id != claimed:
        raise RoleError(
            f"cannot create a task in project {project_id!r} — the plane's "
            f"claimed project is {claimed!r}"
        )


# ---------------------------------------------------------------------------
# create_task / update_task
# ---------------------------------------------------------------------------


def create_task(
    engine: Engine,
    form_id: str,
    goal: str,
    project_id: str,
    task_id: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Create a task under a form (plane-only).

    Status PLANNED, phase = the form's first phase, form_version = the
    registry's latest at creation (no version currently — versioning starts
    on the first change via migration). The task id is a date-prefixed slug
    from the goal unless the caller supplies one.
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    if not goal or not goal.strip():
        raise ValueError("create_task needs a non-empty goal — the charter rides in goal; example: create_task(form_id='feature', goal='<goal, scope, criteria, gates, DoD>', project_id='<project>')")
    form = _latest_form(engine, form_id)
    project = engine.fetchone("SELECT 1 AS ok FROM projects WHERE project_id = %s", (project_id,))
    if project is None:
        raise ValueError(f"no such project: {project_id!r} (add the project first — board Projects tab or `workflow-app init`)")
    _check_plane_scope_project(engine, agent_id, project_id)
    first_phase = (form.get("phases") or [{}])[0].get("phase")
    if not first_phase:
        raise ValueError(f"form {form_id!r} has no phases")
    slug = task_id or _generate_task_id(engine, goal)
    if engine.fetchone("SELECT 1 AS ok FROM tasks WHERE task_id = %s", (slug,)):
        raise ValueError(f"task already exists: {slug!r} — pick a new task_id or omit it to auto-generate, e.g. create_task(form_id='feature', goal='<charter>', project_id='<project>')")
    with engine.transaction():
        now = now_epoch()
        engine.execute(
            """INSERT INTO tasks (task_id, project_id, form_id, form_version, status, phase, goal,
                                  created_at, updated_at, last_action_at)
               VALUES (%s, %s, %s, %s, 'PLANNED', %s, %s, %s, %s, %s)""",
            (slug, project_id, form_id, form["form_version"], first_phase, goal, now, now, now),
        )
        record_audit(engine, "task", slug, "create", agent_id or "plane")
    return _task_or_raise(engine, slug)


def update_task(
    engine: Engine,
    task_id: str,
    goal: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Plane-only update of a task row.

    Only the goal is updatable here: status and phase go through transition,
    the form is immutable (a granted task keeps its recorded form/version).
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    if goal is None:
        raise ValueError("update_task needs something to update (goal) — example: update_task(task_id='<task>', goal='<revised charter>'); status/phase go through transition")
    task = _task_or_raise(engine, task_id)
    _check_plane_scope(engine, agent_id, task)
    require_not_parked(task)
    with engine.transaction():
        engine.execute(
            "UPDATE tasks SET goal = %s, updated_at = %s WHERE task_id = %s",
            (goal, now_epoch(), task_id),
        )
        touch_task(engine, task_id, agent_id or "plane")
        record_audit(engine, "task", task_id, "update", agent_id or "plane")
    return _task_or_raise(engine, task_id)


# ---------------------------------------------------------------------------
# load_config
# ---------------------------------------------------------------------------


def load_config_tool(
    engine: Engine,
    project_id: str | None = None,
    config_key: str | None = None,
    config_value: Any = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Load / apply configuration without restarting the app (plane-only).

    No key: return the effective config for the project (global rows, then
    project-level overrides — same key, project wins). A key without a value
    returns that key's effective value. A key with a value upserts the row
    (scope 'project' when a project_id is given, else 'global') and records
    the change in the audit trail. The form registry is NOT served here.

    ``project_notes`` is the recognized standing-guidance key: project
    scope only, and a write APPENDS the note(s) to the existing list
    (exact repeats deduped, legacy string value read as one note, total
    capped — refused beyond the cap, never truncated) instead of
    replacing prior guidance.
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    if config_key == PROJECT_NOTES_KEY and project_id is None:
        raise ValueError(
            "project_notes is project-scoped standing guidance — pass "
            "project_id: load_config(project_id='<project>', "
            "config_key='project_notes', config_value='<note>')"
        )
    if config_key is not None and config_value is not None:
        if project_id is not None:
            project = engine.fetchone(
                "SELECT 1 AS ok FROM projects WHERE project_id = %s", (project_id,)
            )
            if project is None:
                raise ValueError(f"no such project: {project_id!r}")
        scope = "project" if project_id is not None else "global"
        with engine.transaction():
            existing = engine.fetchone(
                """SELECT config_id, config_value FROM config
                   WHERE scope = %s AND COALESCE(project_id, '') = COALESCE(%s, '')
                   AND config_key = %s""",
                (scope, project_id, config_key),
            )
            stored_value = config_value
            if config_key == PROJECT_NOTES_KEY:
                new_notes = normalize_project_notes(config_value)
                if not new_notes:
                    raise ValueError(
                        "project_notes write needs a non-empty note — "
                        "example: load_config(project_id='<project>', "
                        "config_key='project_notes', "
                        "config_value='never run pytest against the live DB')"
                    )
                prior = normalize_project_notes(
                    parse_json(existing["config_value"]) if existing else None
                )
                merged = prior + [n for n in new_notes if n not in prior]
                total = project_notes_chars(merged)
                if total > MAX_PROJECT_NOTES_CHARS:
                    raise ValueError(
                        f"project_notes for {project_id!r} would grow to "
                        f"{total} chars, over the "
                        f"{MAX_PROJECT_NOTES_CHARS}-char cap (current "
                        f"{project_notes_chars(prior)} chars, "
                        f"{len(prior)} note(s)) — refused, nothing "
                        "written; consolidate the guidance instead of "
                        "appending past the cap"
                    )
                stored_value = merged
            if existing is None:
                engine.execute(
                    """INSERT INTO config (config_key, scope, project_id, config_value, updated_at)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (config_key, scope, project_id, json.dumps(stored_value), now_epoch()),
                )
            else:
                engine.execute(
                    """UPDATE config SET config_value = %s, updated_at = %s
                       WHERE config_id = %s""",
                    (json.dumps(stored_value), now_epoch(), existing["config_id"]),
                )
            record_audit(
                engine, "config", f"{scope}/{project_id or ''}/{config_key}",
                "update", agent_id or "plane",
            )
    effective = _effective_config(engine, project_id)
    if config_key is not None:
        for row in effective:
            if row["config_key"] == config_key:
                value = row["config_value"]
                if config_key == PROJECT_NOTES_KEY:
                    # Canonical list shape even for a legacy string row;
                    # a global row is not project guidance.
                    if row["scope"] != "project":
                        continue
                    value = normalize_project_notes(value)
                return {"config_key": config_key, "value": value,
                        "scope": row["scope"], "project_id": row.get("project_id")}
        if config_key == PROJECT_NOTES_KEY:
            return {"config_key": config_key, "value": [],
                    "scope": "project", "project_id": project_id}
        raise ValueError(f"no such config key: {config_key!r} — load_config(project_id='<project>') lists the effective keys")
    return {"project_id": project_id, "config": effective,
            "app_version": __version__}


# ---------------------------------------------------------------------------
# spawn (rules half; the harness adapter lands in Phase 7)
# ---------------------------------------------------------------------------


def _worker_is_live(engine: Engine, worker_id: str | None, stale_after: int) -> bool:
    """A worker is live by the shared heartbeat/worklog/process verdict."""
    if not worker_id:
        return False
    agent = engine.fetchone(
        """SELECT a.agent_id, a.pid, a.harness, a.node_id,
                  a.last_heartbeat,
                  (SELECT MAX(w.created_at) FROM worklog w
                   WHERE w.agent_id = a.agent_id) AS last_worklog
           FROM agents a WHERE a.agent_id = %s""",
        (worker_id,),
    )
    if agent is None:
        return False
    return agent_live(
        agent, now=now_epoch(), stale_after=stale_after,
        worklog_at=agent.get("last_worklog"),
    )


def _live_worker_owns(engine: Engine, task_id: str) -> str | None:
    """The agent id of a live worker owning the task, or None.

    Live = a holding claim (DECLARED / EXECUTING) whose worker agent is
    live (fresh heartbeat/worklog or a live harness process), or a worker
    agent registered for the task that is live by the same verdict. A
    stale claim / dead agent does not own it — the plane may spawn a
    replacement for a worker that died.
    """
    stale_after = _ladder_value(engine, "stale_after", 30)
    claims = engine.fetchall(
        """SELECT worker_id FROM claims WHERE task_id = %s AND status = ANY(%s)""",
        (task_id, list(HOLDING_CLAIM_STATUSES)),
    )
    for claim in claims:
        if _worker_is_live(engine, claim["worker_id"], stale_after):
            return str(claim["worker_id"])
    worker = engine.fetchone(
        """SELECT agent_id FROM agents
           WHERE task_id = %s AND role = 'worker' ORDER BY last_heartbeat DESC LIMIT 1""",
        (task_id,),
    )
    if worker is not None and _worker_is_live(engine, worker["agent_id"], stale_after):
        return str(worker["agent_id"])
    return None


def _pending_spawn_exists(
    engine: Engine, task_id: str, phase: str,
    role: str | None = None, review_id: int | None = None,
) -> bool:
    """A spawn notice for this task + phase is still pending.

    The notice body is stored as TEXT JSON (design §3.1): fetch the
    pending spawn notices for the task and filter in Python. Reviewer
    spawns are keyed by review_id (one pending spawn per review slot);
    other roles keep the task+phase key.
    """
    for row in engine.fetchall(
        """SELECT body FROM notices
           WHERE task_id = %s AND notice_type = 'spawn' AND is_pending""",
        (task_id,),
    ):
        body = parse_json(row.get("body")) or {}
        if not isinstance(body, dict):
            continue
        if role == "reviewer":
            if body.get("role") == "reviewer" and review_id is not None \
                    and body.get("review_id") == review_id:
                return True
        elif body.get("phase") == phase and body.get("role") != "reviewer":
            return True
    return False


def _pending_review_slot(engine: Engine, task_id: str, phase: str):
    """The oldest unrecorded review slot for task+phase, or None."""
    return engine.fetchone(
        """SELECT review_id, reviewer FROM reviews
           WHERE task_id = %s AND phase = %s AND verdict IS NULL
           ORDER BY review_id LIMIT 1""",
        (task_id, phase),
    )


def spawn(
    engine: Engine,
    role: str,
    task_id: str,
    phase: str,
    agent_id: str | None = None,
    node_id: str | None = None,
    review_id: int | None = None,
    human_spawn: bool = False,
    worker_id: str | None = None,
) -> dict[str, Any]:
    """Spawn an agent for a task phase (plane-only; board/CLI = human).

    The app owns the shared rules; the harness adapter owns the
    mechanics. This half validates the spawn and records it as a notice
    (notice_type "spawn") for the role — the adapter consumes it to spawn
    the process. The session itself is recorded when the spawned agent
    registers (register_agent).

    Worker spawn keeps no-fix-worker + the holding-claim duplicate
    block. There is no reviewer workflow role: role='reviewer' is
    refused. Review runs as the plane's harness-native review-subagent
    (request_review -> dispatch -> record_review), never as spawn().

    Authorization (2027-01-01 ruling): a plane agent spawns a worker
    only on explicit human order — handoff != spawn, and a missing/dead
    target worker is not authorization (auto-spawn config may come
    later; none now). The DB cannot verify a chat order, so this is
    instruction/tool-description enforced, not a mechanical gate: a
    self-asserted order flag would be fake security. Human board/CLI
    spawn (human_spawn=True) is the human ordering directly.
    """
    use_actor(agent_id or ("human" if human_spawn else "plane"))
    require_role(engine, agent_id, "plane")
    # Node pause: no new work starts on a paused node. The board/CLI
    # callers pass node_id (they have no agent row); the plane's own
    # node comes from its registration.
    if node_id is not None:
        require_not_paused(engine, node_id, "spawn")
    else:
        require_agent_not_paused(engine, agent_id, "spawn")
    if role not in ROLES:
        if role == "reviewer":
            raise RoleError(
                "unknown role: 'reviewer' (expected one of "
                f"{', '.join(ROLES)}) — reviewer role removed: use "
                "request_review(task_id=..., phase=..., base_commit=..., "
                "head_commit=...), dispatch your harness-native "
                "review-subagent, then record_review(..., run_id=..., "
                "agent_id=...)"
            )
        raise RoleError(f"unknown role: {role!r} (expected one of {', '.join(ROLES)})")
    task = _task_or_raise(engine, task_id)
    _check_plane_scope(engine, agent_id, task)
    require_not_parked(task)
    if role == "reviewer":
        raise RoleError(
            "reviewer role removed — review is the plane's harness-native "
            "review-subagent: request_review(...), dispatch the subagent, "
            "then record_review(..., run_id=..., agent_id=...)"
        )
    form = _recorded_form(engine, task)
    entry = _phase_entry(form, phase)
    if entry is None:
        raise ValueError(
            f"phase {phase!r} is not in form {task['form_id']!r}'s phases"
        )
    if role == "worker":
        actor = entry.get("actor")
        if actor == "plane":
            raise RoleError(
                f"phase {phase!r} actor is {actor!r}, not 'worker' — "
                "intake/charter are plane-owned (gather requirement + "
                "context, prepare the charter and requirements); spawn a "
                "worker only for a worker-actor phase — the worker reads "
                "the prepared requirements only"
            )
    if role == "worker" and phase != task["phase"]:
        # Spawn boundary (2026-12-30 defect): a worker can only claim
        # the task's current phase, so spawning ahead of / behind the
        # phase pointer strands the session (it cannot declare/claim).
        # The plane moves the task first (legal transition), then spawns.
        raise RoleError(
            f"spawn phase {phase!r} is not the task's current phase "
            f"{task['phase']!r} — a worker claims only the current phase; "
            "legal route: transition the task to the phase first (FAIL "
            "edge with evidence where the gate failed), then spawn; a "
            "refused transition is surfaced to the human, never worked "
            "around by spawning ahead of the pointer"
        )
    slot_id: int | None = None
    if role == "reviewer":
        if review_id is not None:
            slot = engine.fetchone(
                """SELECT review_id, task_id, phase, verdict FROM reviews
                   WHERE review_id = %s""",
                (review_id,),
            )
            if slot is None or slot["task_id"] != task_id or slot["phase"] != phase:
                raise ValueError(
                    f"review slot {review_id} does not belong to task "
                    f"{task_id!r} phase {phase!r} — spawn the reviewer for "
                    "the slot request_review reserved, e.g. "
                    f"spawn(role='reviewer', task_id={task_id!r}, phase={phase!r})"
                )
            if slot.get("verdict") is not None:
                raise ValueError(
                    f"review slot {review_id} already recorded verdict "
                    f"{slot['verdict']!r} — nothing left to review"
                )
            slot_id = int(slot["review_id"])
        else:
            pending = _pending_review_slot(engine, task_id, phase)
            if pending is not None:
                slot_id = int(pending["review_id"])
            elif not human_spawn:
                raise ValueError(
                    f"no pending review slot for task {task_id!r} phase "
                    f"{phase!r} — reserve one first: "
                    f"request_review(task_id={task_id!r}, phase={phase!r}), "
                    "then spawn(role='reviewer', ...). (A human board/CLI "
                    "spawn creates the slot itself.)"
                )
        if slot_id is not None and _pending_spawn_exists(
            engine, task_id, phase, role="reviewer", review_id=slot_id
        ):
            raise RoleError(
                f"duplicate spawn blocked: a reviewer spawn for review "
                f"slot {slot_id} (task {task_id!r} phase {phase!r}) is "
                "still pending"
            )
    else:
        owner = _live_worker_owns(engine, task_id)
        if owner is not None:
            raise RoleError(
                f"no-fix-worker: live worker {owner} already owns task {task_id!r}; "
                "the plane never spawns a fix/replacement worker while a live "
                "worker owns the task — legal routes: route the fix to that "
                "worker (fill_decision gate='fix-routing', "
                f"routed_to={owner!r}), request_review(...) for a review-subagent, or release_claim(claim_id=<holding claim>) "
                "first if the claim itself is the blocker"
            )
        holding = engine.fetchone(
            """SELECT claim_id, worker_id FROM claims WHERE task_id = %s AND phase = %s
               AND status = ANY(%s)""",
            (task_id, phase, list(HOLDING_CLAIM_STATUSES)),
        )
        if holding is not None and _worker_is_live(
            engine, holding["worker_id"], _ladder_value(engine, "stale_after", 30)
        ):
            raise RoleError(
                f"duplicate spawn blocked: claim {holding['claim_id']} already holds "
                f"task {task_id!r} phase {phase!r}"
            )
        if _pending_spawn_exists(engine, task_id, phase):
            raise RoleError(
                f"duplicate spawn blocked: a spawn notice for task {task_id!r} "
                f"phase {phase!r} is still pending"
            )
    # The spawn notice names the node it is for (design §2.5, item 5):
    # the plane's node, so only that node's adapter consumes it. An
    # unregistered caller (the board) has no node — the notice carries
    # none, and the adapter falls back to "projects whose repo it has".
    target_node_id = node_id
    if target_node_id is None and agent_id is not None:
        plane_row = engine.fetchone(
            "SELECT node_id FROM agents WHERE agent_id = %s", (agent_id,)
        )
        if plane_row is not None:
            target_node_id = plane_row.get("node_id")
    actor = agent_id or ("human" if human_spawn else "plane")
    with engine.transaction():
        if role == "reviewer" and slot_id is None:
            # Human spawn with no pending slot: create it (author human).
            row = engine.fetchone(
                """INSERT INTO reviews (task_id, phase, reviewer, verdict,
                                        findings, author, created_at)
                   VALUES (%s, %s, NULL, NULL, '[]', 'human', %s)
                   RETURNING review_id""",
                (task_id, phase, now_epoch()),
            )
            slot_id = int(row["review_id"])
            engine.execute(
                """INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
                   VALUES (%s, 'plane', 'review_subagent_assignment', %s, %s)""",
                (task_id, json.dumps({"task_id": task_id, "phase": phase,
                                      "review_id": slot_id}), now_epoch()),
            )
            record_audit(engine, "task", task_id,
                         f"request_review:{phase}:human-spawn", actor)
        body = {
            "role": role,
            "task_id": task_id,
            "phase": phase,
            "form_id": task["form_id"],
            "form_version": task["form_version"],
            "target_node_id": target_node_id,
        }
        if slot_id is not None:
            body["review_id"] = slot_id
        if worker_id is not None:
            body["worker_id"] = worker_id
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
               VALUES (%s, %s, 'spawn', %s, %s)""",
            (task_id, role, json.dumps(body), now_epoch()),
        )
        touch_task(engine, task_id, actor)
        record_audit(engine, "task", task_id, f"spawn:{role}:{phase}", actor)
    result = {
        "spawned": True,
        "role": role,
        "task_id": task_id,
        "phase": phase,
        "form_id": task["form_id"],
        "form_version": task["form_version"],
        "adapter": "pending (Phase 7: the harness adapter consumes the spawn notice)",
    }
    if slot_id is not None:
        result["review_id"] = slot_id
    if worker_id is not None:
        result["worker_id"] = worker_id
        # Routing liveness (2026-12-24): naming a dead worker is a
        # warning, not a refusal. (Spawn itself needs a human order —
        # see docstring; a dead seat alone never authorizes it.)
        if not _worker_is_live(
            engine, worker_id, _ladder_value(engine, "stale_after", 30)
        ):
            result["warning"] = (
                f"named worker {worker_id!r} has no fresh heartbeat, "
                "worklog, or live process (dead or unknown) — this spawn "
                "creates a new session; "
                "do not route work to the named worker, route to the "
                "spawned session once it declares")
    return result


# ---------------------------------------------------------------------------
# ratify (mechanical half) and closecheck (decision #15)
# ---------------------------------------------------------------------------


def _required_artifacts_for_phase(
    engine: Engine, task_id: str, form: dict[str, Any], phase: str
) -> dict[str, Any]:
    """Check the required artifacts of ONE phase exist.

    kind "row" artifacts are checked against their table (qa / reviews /
    decisions); kind "document" artifacts against the artifacts table
    (filled by submit_artifact, Phase 4). Only required artifacts are
    checked. Returns {"ok": bool, "missing": [...], "uncheckable": [...]}.

    Manual-test close semantics live in workflow_app.closeproof: a
    CAMPAIGN question-decision never satisfies the close row (go-decisions authorize, never close); the evidence
    doc set is charter-instruction-count driven.
    """
    from workflow_app import closeproof  # local import: avoid cycle

    by_name = {art.get("name"): art for art in form.get("artifacts") or []}
    phase_entry = _phase_entry(form, phase)
    if phase_entry is None:
        return {"ok": False, "missing": [f"unknown phase {phase!r}"], "uncheckable": []}
    missing: list[str] = []
    uncheckable: list[str] = []
    for name in phase_entry.get("artifacts") or []:
        art = by_name.get(name)
        if art is None or not art.get("required"):
            continue
        if art.get("kind") == "row":
            table = ROW_ARTIFACT_TABLES.get(name)
            if table is None:
                uncheckable.append(name)
                continue
            if name == "manual-testing.md":
                if not closeproof.close_row_satisfied(engine, task_id, phase, name, table):
                    missing.append(name)
            else:
                row = engine.fetchone(
                    f"SELECT 1 AS ok FROM {table} WHERE task_id = %s", (task_id,)
                )
                if row is None:
                    missing.append(name)
        else:
            include = True
            if (
                phase == "smoke-test"
                and name.startswith(closeproof.EVIDENCE_DOC_STEM)
            ):
                # Evidence docs ride the charter-count set, not the
                # declaration's single name (see closeproof.close_doc_set).
                include = False
            if include:
                row = engine.fetchone(
                    "SELECT 1 AS ok FROM artifacts WHERE task_id = %s AND name = %s",
                    (task_id, name),
                )
                if row is None:
                    missing.append(name)
    if phase in closeproof.SMOKE_PHASES:
        for miss in closeproof.close_doc_set(engine, task_id, form, phase)["missing"]:
            if miss not in missing:
                missing.append(miss)
    return {"ok": not missing and not uncheckable, "missing": missing,
            "uncheckable": uncheckable}


def _required_artifacts_exist(
    engine: Engine, task_id: str, form: dict[str, Any], phase: str
) -> dict[str, Any]:
    """Check the required prerequisite artifacts for claiming a phase exist.

    At grant time the claimed phase's own artifacts do not exist yet — they
    are the work the grant authorises. What must exist is the work that
    justifies entering the phase: the required artifacts of the phases
    *before* the claimed phase in the form's order (e.g. claiming impl
    requires the charter's brief-impl.md to be recorded). Returns
    {"ok": bool, "missing": [...], "uncheckable": [...]}.
    """
    phases = form.get("phases") or []
    names = [entry.get("phase") for entry in phases]
    if phase not in names:
        return {"ok": False, "missing": [f"unknown phase {phase!r}"], "uncheckable": []}
    missing: list[str] = []
    uncheckable: list[str] = []
    for entry in phases[: names.index(phase)]:
        result = _required_artifacts_for_phase(engine, task_id, form, entry.get("phase"))
        missing.extend(result["missing"])
        uncheckable.extend(result["uncheckable"])
    return {"ok": not missing and not uncheckable, "missing": missing,
            "uncheckable": uncheckable}


# ---------------------------------------------------------------------------
# ratify (mechanical half) and closecheck (decision #15)
# ---------------------------------------------------------------------------

# The name under which submitted close evidence is stored as an artifact.
CLOSE_EVIDENCE_ARTIFACT = "close-evidence"

# A human-decision gate is satisfied by a decisions row whose verdict is
# not a refusal. The gates' own verdicts (proceed, APPROVE, CAMPAIGN /
# WAIVE, PASS, FIX / DROP / DEFER, self-fix / separate-task / ...) all
# resolve the gate; only REJECT / FAIL refuse it.
NEGATIVE_DECISION_VERDICTS = ("REJECT", "FAIL")


def _recorded_form(engine: Engine, task: dict[str, Any]) -> dict[str, Any]:
    """The task's recorded form version — never the registry's latest.

    A granted task keeps its recorded form/version; the tools validate
    against it.
    """
    row = engine.fetchone(
        """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                  charter_requirements, done_criteria, carve_outs
           FROM forms WHERE form_id = %s AND form_version = %s""",
        (task["form_id"], task["form_version"]),
    )
    if row is None:
        raise ValueError(
            f"no such form: {task['form_id']!r} (version {task['form_version']})"
        )
    return parse_json_fields(
        row, "phases", "gates", "artifacts", "charter_requirements",
        "done_criteria", "carve_outs",
    )


def _status_change_legal(
    engine: Engine, task: dict[str, Any], from_status: str, to_status: str
) -> bool:
    """A status change is legal if it is no change or a transition-table row.

    The table's rows for the task's recorded form version, or the global
    rows (form_id NULL).
    """
    if from_status == to_status:
        return True
    row = engine.fetchone(
        """SELECT 1 AS ok FROM transitions
           WHERE from_status = %s AND to_status = %s
           AND (form_id IS NULL OR (form_id = %s AND form_version = %s))""",
        (from_status, to_status, task["form_id"], task["form_version"]),
    )
    return row is not None


def _store_close_evidence(
    engine: Engine, task_id: str, phase: str, evidence: Any
) -> dict[str, Any]:
    """Store submitted close evidence as an artifact row.

    The evidence is the CLOSE's record (auditable via the artifacts table);
    its presence is not a verdict — the verdict is the returned "passed"
    and the audit entry.
    """
    row = engine.fetchone(
        """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref, created_at)
           VALUES (%s, %s, %s, 'document', false, %s, %s)
           RETURNING artifact_id, task_id, name, phase, kind, required,
                     content_ref, created_at""",
        (task_id, CLOSE_EVIDENCE_ARTIFACT, phase, json.dumps(evidence), now_epoch()),
    )
    assert row is not None
    return row


def _latest_close_evidence(
    engine: Engine, task_id: str, phase: str
) -> dict[str, Any] | None:
    """The latest stored close evidence for a phase, parsed, or None."""
    row = engine.fetchone(
        """SELECT content_ref FROM artifacts
           WHERE task_id = %s AND name = %s AND phase = %s
           ORDER BY artifact_id DESC LIMIT 1""",
        (task_id, CLOSE_EVIDENCE_ARTIFACT, phase),
    )
    if row is None or not row.get("content_ref"):
        return None
    try:
        value = json.loads(row["content_ref"])
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _latest_released_claim(engine: Engine, task_id: str) -> dict[str, Any] | None:
    """The most recent RELEASED claim for the task (the previous phase's work).

    transition releases the previous phase's holding claims when the phase
    moves, so the latest RELEASED claim is the claim that did the previous
    phase's work — the claim whose close-evidence ratify re-verifies.
    """
    return engine.fetchone(
        """SELECT claim_id, worker_id, phase, resource_tokens, status FROM claims
           WHERE task_id = %s AND status = 'RELEASED'
           ORDER BY claim_id DESC LIMIT 1""",
        (task_id,),
    )


def _release_holding_claims(engine: Engine, task_id: str, phase: str) -> int:
    """Release the holding claims (DECLARED / EXECUTING) for a phase.

    The worker's tokens are released when the phase moves; the task is
    ready for its next phase. Returns the number released. Claim-change
    signal (B5): one release notice per released claim to the worker
    seat — the phase move is the plane's call, the worker learns its
    tokens are gone from the notice, not by re-reading the claim row.
    """
    rows = engine.fetchall(
        """SELECT claim_id, worker_id, resource_tokens FROM claims
           WHERE task_id = %s AND phase = %s AND status = ANY(%s)""",
        (task_id, phase, list(HOLDING_CLAIM_STATUSES)),
    )
    released = engine.execute(
        """UPDATE claims SET status = 'RELEASED'
           WHERE task_id = %s AND phase = %s AND status = ANY(%s)""",
        (task_id, phase, list(HOLDING_CLAIM_STATUSES)),
    )
    for row in rows:
        claim_change_notice(
            engine, "release", task_id=task_id, claim_id=row["claim_id"],
            worker_id=row["worker_id"], phase=phase, status="RELEASED",
            recipient_role="worker",
            resource_tokens=parse_json(row.get("resource_tokens")) or [],
        )
    return released


def _phase_gate(form: dict[str, Any], phase: str) -> dict[str, Any] | None:
    """The gate dict declared for a phase, or None (no gate / unknown)."""
    entry = _phase_entry(form, phase)
    gate_name = entry.get("gate") if entry is not None else None
    if gate_name is None:
        return None
    return next(
        (item for item in form.get("gates") or [] if item.get("gate") == gate_name),
        None,
    )


def _phase_gate_type(form: dict[str, Any], phase: str) -> str | None:
    """Gate type for a phase ("human decision" / "plane check" /
    "tool check"), or None when the phase has no (known) gate. Only
    "tool check" gates produce gate-command close evidence."""
    gate = _phase_gate(form, phase)
    return gate.get("type") if gate is not None else None


def _phase_gate_check(
    engine: Engine, task_id: str, form: dict[str, Any], phase: str
) -> dict[str, Any]:
    """Check the leaving phase's gate is satisfied.

    - "human decision" gate: a decisions row for the gate with a verdict
      that is not a refusal (REJECT / FAIL).
    - "plane check" gate with PASS/FAIL verdicts (section-3-1,
      test-result-review): a reviews row for the phase (or the gate name)
      with verdict PASS.
    - "tool check" gate (unit-test-close): a close-evidence artifact for
      the phase (the gate command ran and was verified by closecheck).
    - "plane check" fix-routing ("routed") and anything else: no record
      exists for the routing yet, so the artifacts check is the gate —
      noted as a gap, not a pass.
    Returns {"ok": bool, "reason": str}.
    """
    entry = _phase_entry(form, phase)
    gate_name = entry.get("gate") if entry is not None else None
    if gate_name is None:
        return {"ok": True, "reason": "phase has no gate"}
    gate = _phase_gate(form, phase)
    if gate is None:
        return {"ok": False, "reason": f"phase {phase!r} names unknown gate {gate_name!r}"}
    gate_type = gate.get("type")
    verdicts = gate.get("verdicts") or []
    if gate_type == "human decision":
        # Only a RELEASED / CONSUMED decision satisfies the gate — a HELD
        # decision is filled but not yet released by the human (Phase 5:
        # the plane reads the release state, it never interprets release).
        row = engine.fetchone(
            """SELECT 1 AS ok FROM decisions WHERE task_id = %s AND gate = %s
               AND verdict NOT IN ('REJECT', 'FAIL')
               AND status IN ('RELEASED', 'CONSUMED')""",
            (task_id, gate_name),
        )
        if row is not None:
            return {"ok": True}
        return {
            "ok": False,
            "reason": f"no RELEASED decision recorded for human gate {gate_name!r}",
        }
    if gate_type == "plane check" and "PASS" in verdicts and "FAIL" in verdicts:
        row = engine.fetchone(
            """SELECT 1 AS ok FROM reviews WHERE task_id = %s
               AND (phase = %s OR phase = %s) AND verdict = 'PASS'""",
            (task_id, phase, gate_name),
        )
        if row is not None:
            return {"ok": True}
        return {
            "ok": False,
            "reason": f"no PASS review recorded for gate {gate_name!r}",
        }
    if gate_type == "tool check":
        if _latest_close_evidence(engine, task_id, phase) is not None:
            return {"ok": True}
        return {
            "ok": False,
            "reason": f"no close evidence recorded for tool gate {gate_name!r} "
            f"— run closecheck(task_id={task_id!r}, phase={phase!r}, "
            "evidence={...}) first",
        }
    return {"ok": True, "reason": f"gate {gate_name!r} has no recorded verdict to check"}


def ratify(
    engine: Engine, claim_id: int, agent_id: str | None = None
) -> dict[str, Any]:
    """Mechanical ratification of a claim (plane-only).

    Runs the checks — the claim exists and is in a ratifiable state, the
    phase's required artifacts exist, the evidence shape passes, and the
    previous phase's stored close-evidence re-verifies mechanically (gate
    command exited 0 with verbatim output; the diff touches only the
    previous claim's domain). Fail-closed: a claim is granted (EXECUTING)
    only when every check passes; otherwise it is DENIED with the reason.
    Substantive ratification stays with a fresh reviewer agent; the plane
    records that verdict through record_review (Phase 4).
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    claim = engine.fetchone(
        """SELECT claim_id, task_id, worker_id, phase, resource_tokens, status, reason, created_at
           FROM claims WHERE claim_id = %s""",
        (claim_id,),
    )
    if claim is None:
        raise ValueError(f"no such claim: {claim_id} — claim_id is the integer id returned by claim, e.g. ratify(claim_id=42)")
    task = _task_or_raise(engine, claim["task_id"])
    _check_plane_scope(engine, agent_id, task)
    require_not_parked(task)
    # One ratification per phase (2026-12-31): re-ratifying a claim that
    # is already EXECUTING, a phase that already has an EXECUTING claim,
    # or a live DECLARED claim with post-grant activity is a no-op
    # refusal — never DENY/revoke the live claim out from under the
    # worker (that deadlocked closecheck: no holding claim remained).
    # The plane waits for the phase to finish; closecheck/transition
    # are the legal route from here.
    def _noop(reason: str, *, ratified: bool) -> dict[str, Any]:
        return {"claim_id": claim_id, "ratified": ratified,
                "status": claim["status"], "already_ratified": True,
                "reason": reason,
                "checks": {"claim_state": {"ok": False, "reason": reason}}}
    if claim["status"] == "EXECUTING":
        return _noop(
            "claim already EXECUTING — one ratification per phase; "
            "no-op, claim unchanged. Wait for the phase to finish: "
            "closecheck → verify evidence → fill gate → transition",
            ratified=True)
    if claim["status"] in ("DECLARED", "CHALLENGED"):
        other = engine.fetchone(
            """SELECT claim_id FROM claims WHERE task_id = %s AND phase = %s
               AND status = 'EXECUTING' AND claim_id <> %s LIMIT 1""",
            (claim["task_id"], claim["phase"], claim_id))
        if other is not None:
            return _noop(
                f"phase {claim['phase']!r} already ratified "
                f"(claim {other['claim_id']} EXECUTING) — one "
                "ratification per phase; no-op, this claim unchanged",
                ratified=False)
        activity = engine.fetchone(
            """SELECT 1 AS ok FROM (
                 SELECT created_at FROM worklog
                 WHERE task_id = %s AND agent_id = %s AND created_at > %s
                 LIMIT 1
               ) a""",
            (claim["task_id"], claim["worker_id"], claim["created_at"]),
        ) or engine.fetchone(
            """SELECT 1 AS ok FROM (
                 SELECT a.created_at FROM artifacts a
                 JOIN audit_trail t
                   ON t.entity = 'artifact' AND t.action LIKE 'submit:%%'
                  AND split_part(t.action, ':', 2) = a.name
                  AND t.actor = %s AND t.entity_id = a.artifact_id::text
                 WHERE a.task_id = %s AND a.created_at > %s
                 LIMIT 1
               ) a""",
            (claim["worker_id"], claim["task_id"], claim["created_at"]),
        )
        if activity is not None:
            return _noop(
                "claim is DECLARED but its worker has post-grant "
                "activity (worklog/artifact after the claim) — the "
                "worker is live on this phase; post-grant closes "
                "need NO ratify. No-op, claim unchanged (not DENIED). "
                "Legal route: closecheck → verify evidence → fill "
                "gate → transition (transition releases the claim)",
                ratified=False)
    checks: dict[str, Any] = {}
    if claim["status"] not in ("DECLARED", "CHALLENGED"):
        checks["claim_state"] = {
            "ok": False,
            "reason": f"claim is {claim['status']!r}, not DECLARED/CHALLENGED",
        }
    else:
        checks["claim_state"] = {"ok": True}
    if claim["phase"] != task["phase"]:
        checks["phase_matches_task"] = {
            "ok": False,
            "reason": f"claim is for phase {claim['phase']!r} but the task "
            f"is at phase {task['phase']!r} (the plane moves the task to the "
            "phase first, via transition)",
        }
    else:
        checks["phase_matches_task"] = {"ok": True}
    form = _recorded_form(engine, task)
    artifacts = _required_artifacts_exist(engine, claim["task_id"], form, claim["phase"])
    checks["artifacts_exist"] = {
        "ok": artifacts["ok"],
        "missing": artifacts["missing"],
        "uncheckable": artifacts["uncheckable"],
    }
    reason = (claim.get("reason") or "").strip()
    tokens = parse_json(claim.get("resource_tokens")) or []
    checks["evidence_shape"] = {
        "ok": bool(reason) and bool(tokens),
        "reason_present": bool(reason),
        "tokens_present": bool(tokens),
    }
    # Gate-command / diff checks (decision #15): the previous phase's
    # stored close-evidence, re-verified mechanically against the previous
    # claim's tokens (the domain that work was done under). The previous
    # phase is the most recent RELEASED claim — transition releases the
    # previous phase's holding claims when the phase moves. The first phase
    # has no previous phase, so the checks pass vacuously.
    prev_claim = _latest_released_claim(engine, claim["task_id"])
    if prev_claim is None:
        checks["gate_command"] = {
            "ok": True,
            "reason": "first phase: no previous CLOSE to verify",
        }
        checks["diff_domain"] = {
            "ok": True,
            "reason": "first phase: no previous CLOSE to verify",
        }
    elif _phase_gate_type(form, prev_claim["phase"]) != "tool check":
        # Only tool-check gates produce gate-command close evidence.
        # A human-decision / plane-check previous phase closed on its
        # verdict (transition already checked that gate); demanding
        # close evidence here deadlocked the task — no such evidence
        # can ever be recorded for it (2026-12-23 bug).
        prev_phase = prev_claim["phase"]
        gate_type = _phase_gate_type(form, prev_phase) or "no gate"
        reason = (
            f"previous phase {prev_phase!r} closed on a {gate_type} gate; "
            "no gate-command close evidence applies"
        )
        checks["gate_command"] = {"ok": True, "reason": reason}
        checks["diff_domain"] = {"ok": True, "reason": reason}
    else:
        prev_phase = prev_claim["phase"]
        prev_evidence = _latest_close_evidence(engine, claim["task_id"], prev_phase)
        if prev_evidence is None:
            checks["gate_command"] = {
                "ok": False,
                "reason": f"no close evidence recorded for the previous phase "
                f"{prev_phase!r} (run closecheck(task_id={claim['task_id']!r}, "
                f"phase={prev_phase!r}, evidence={{...}}) first)",
            }
            checks["diff_domain"] = {
                "ok": False,
                "reason": f"no close evidence recorded for the previous phase "
                f"{prev_phase!r} (run closecheck(task_id={claim['task_id']!r}, "
                f"phase={prev_phase!r}, evidence={{...}}) first)",
            }
        else:
            verified = verify_close_evidence(
                prev_evidence, parse_json(prev_claim.get("resource_tokens")) or []
            )
            checks["gate_command"] = verified["checks"].get(
                "gate_command", {"ok": False, "reason": "no gate_command check"}
            )
            checks["diff_domain"] = verified["checks"].get(
                "diff_domain", {"ok": False, "reason": "no diff_domain check"}
            )
            excerpt_check = verified["checks"].get("excerpt_consistency", {})
            if not excerpt_check.get("ok"):
                checks["diff_domain"] = {
                    "ok": False,
                    "reason": excerpt_check.get("reason", "excerpt check failed"),
                }
    failed = [name for name, check in checks.items() if not check.get("ok")]
    if failed:
        reason_text = "; ".join(
            f"{name}: {checks[name].get('reason') or checks[name].get('blocked') or 'failed'}"
            for name in failed
        )
        with engine.transaction():
            engine.execute(
                "UPDATE claims SET status = 'DENIED', reason = %s WHERE claim_id = %s",
                (reason_text, claim_id),
            )
            touch_task(engine, claim["task_id"], agent_id or "plane")
            record_audit(engine, "claim", str(claim_id), "ratify:denied",
                         agent_id or "plane")
            claim_change_notice(
                engine, "revoke", task_id=claim["task_id"], claim_id=claim_id,
                worker_id=claim["worker_id"], phase=claim["phase"],
                status="DENIED", recipient_role="worker",
                resource_tokens=parse_json(claim.get("resource_tokens")) or [],
                reason=reason_text,
            )
        return {"claim_id": claim_id, "ratified": False, "reason": reason_text,
                "checks": checks}
    with engine.transaction():
        engine.execute(
            "UPDATE claims SET status = 'EXECUTING' WHERE claim_id = %s", (claim_id,)
        )
        touch_task(engine, claim["task_id"], agent_id or "plane")
        record_audit(engine, "claim", str(claim_id), "ratify:granted",
                     agent_id or "plane")
        claim_change_notice(
            engine, "grant", task_id=claim["task_id"], claim_id=claim_id,
            worker_id=claim["worker_id"], phase=claim["phase"],
            status="EXECUTING", recipient_role="worker",
            resource_tokens=parse_json(claim.get("resource_tokens")) or [],
        )
    return {"claim_id": claim_id, "ratified": True,
            "status": "EXECUTING", "checks": checks}


def closecheck(
    engine: Engine,
    task_id: str,
    evidence: Any = None,
    agent_id: str | None = None,
    phase: str | None = None,
) -> dict[str, Any]:
    """Verify submitted close evidence mechanically (plane-only) — decision #15.

    The agent runs the gate command in the project's worktree and submits
    the verbatim output, the diff, and the excerpts as evidence. The tool
    verifies the evidence mechanically (shape, presence, internal
    consistency, write-domain membership against the claim's tokens) and
    never runs project code. The target phase's required artifacts must
    also exist (the CLOSE's work product). The evidence is stored as a
    "close-evidence" artifact for the target phase, and the verdict is
    returned (passed True/False with the per-check results) and recorded
    in the audit trail. A failed check means the CLOSE is not verified —
    the plane tells the worker what to fix; it does not raise.

    ``phase`` defaults to the task's current phase. An earlier phase may
    be targeted explicitly (recovery: a tool-check phase advanced past
    without recorded evidence — crash, skipped closecheck, import — can
    still record it; plane-only, audited, idempotent). A later or
    unknown phase is refused. Earlier-phase recovery does not require a
    holding claim on the current phase; the target phase's latest claim
    (any status) supplies the tokens when one exists.
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    task = _task_or_raise(engine, task_id)
    _check_plane_scope(engine, agent_id, task)
    require_not_parked(task)
    form = _recorded_form(engine, task)
    names = [entry.get("phase") for entry in form.get("phases") or []]
    target_phase = phase if phase is not None else task["phase"]
    if target_phase not in names:
        raise ValueError(
            f"phase {target_phase!r} is not in form {task['form_id']!r}'s "
            f"phases — example: closecheck(task_id={task_id!r}, "
            f"phase={task['phase']!r}, evidence={{...}})"
        )
    # A phase name may occur twice in a form; the task row stores the
    # name, not the occurrence. Use first occurrences (as transition
    # does): a target whose first occurrence is after the current
    # phase's first occurrence is later and refused.
    current_index = names.index(task["phase"]) if task["phase"] in names else -1
    target_index = names.index(target_phase)
    if target_index > current_index:
        raise ValueError(
            f"closecheck phase {target_phase!r} is later than the task's "
            f"current phase {task['phase']!r} — close evidence is recorded "
            "for the current or an earlier phase only, example: "
            f"closecheck(task_id={task_id!r}, phase={task['phase']!r}, "
            "evidence={...})"
        )
    checks: dict[str, Any] = {}
    artifacts = _required_artifacts_for_phase(engine, task_id, form, target_phase)
    checks["artifacts_exist"] = {
        "ok": artifacts["ok"],
        "missing": artifacts["missing"],
        "uncheckable": artifacts["uncheckable"],
    }
    if target_phase == task["phase"]:
        claim_row = engine.fetchone(
            """SELECT claim_id, worker_id, phase, resource_tokens, status FROM claims
               WHERE task_id = %s AND phase = %s AND status = ANY(%s)
               ORDER BY claim_id DESC LIMIT 1""",
            (task_id, target_phase, list(HOLDING_CLAIM_STATUSES)),
        )
    else:
        claim_row = engine.fetchone(
            """SELECT claim_id, worker_id, phase, resource_tokens, status FROM claims
               WHERE task_id = %s AND phase = %s
               ORDER BY claim_id DESC LIMIT 1""",
            (task_id, target_phase),
        )
    tokens = (
        parse_json(claim_row.get("resource_tokens"))
        if claim_row is not None else None
    )
    result = verify_close_evidence(evidence, tokens)
    checks.update(result["checks"])
    if claim_row is None and target_phase == task["phase"]:
        checks["claim"] = {
            "ok": False,
            "reason": "no holding claim for the task's current phase — "
            "claim the phase first",
        }
    elif claim_row is None:
        checks["claim"] = {
            "ok": True,
            "reason": f"no claim recorded for earlier phase {target_phase!r}; "
            "evidence verified without a claim domain",
        }
    else:
        checks["claim"] = {"ok": True, "claim_id": claim_row["claim_id"]}
    passed = all(check.get("ok") for check in checks.values())
    with engine.transaction():
        _store_close_evidence(
            engine, task_id, target_phase,
            evidence if isinstance(evidence, dict) else {"raw": evidence},
        )
        touch_task(engine, task_id, agent_id or "plane")
        record_audit(
            engine, "task", task_id,
            f"closecheck:{target_phase}:{'pass' if passed else 'fail'}",
            agent_id or "plane",
        )
    return {"task_id": task_id, "phase": target_phase, "passed": passed,
            "checks": checks}


def transition(
    engine: Engine,
    task_id: str,
    phase: str | None = None,
    evidence: str | None = None,
    to_status: str | None = None,
    agent_id: str | None = None,
    human_order: bool = False,
) -> dict[str, Any]:
    """Move a task to its next phase (plane-only) — decision #14.

    A phase move: the target must be a later phase in the form's phases[]
    order (the plane justifies a skip via a carve-out; the tool checks the
    order), or the reopen case (current status DONE, target phase's status
    IN_PROGRESS, evidence = the CR). The status is set to the target
    phase's declared status; the status change must be a legal transition
    table row (or no change). The leaving phase's required artifacts must
    exist and its gate must be satisfied. The previous phase's holding
    claims are RELEASED. The phase + status write is atomic.
    A status-only move (phase None, to_status given) is allowed only for
    CANCEL (human-ordered, evidence = the order / reason required); the
    phase is unchanged and the task becomes terminal. No transition is
    allowed from a terminal status (CANCEL / DELIVERED).
    """
    use_actor(agent_id or "plane")
    is_cancel = phase is None and to_status == "CANCEL"
    if is_cancel:
        # Human order only, overrides all process/gates/claims/pause/park.
        if not human_order and agent_id != "human":
            raise ValueError("cancel is human-order only — legal route: human board cancel, or transition(task_id=..., to_status='CANCEL', evidence='<verbatim human order>', human_order=True) relaying the human order; agents surface, never block or self-cancel")
        if not (evidence or "").strip():
            raise ValueError("cancelling needs evidence (verbatim human order) — example: transition(task_id='<task>', to_status='CANCEL', evidence='<human order>', human_order=True)")
        task = _task_or_raise(engine, task_id)
        if task["status"] == "CANCEL":
            return task
        with engine.transaction():
            engine.execute("UPDATE tasks SET status='CANCEL', updated_at=%s WHERE task_id=%s", (now_epoch(), task_id))
            engine.execute("UPDATE claims SET status='RELEASED' WHERE task_id=%s AND status IN ('DECLARED','EXECUTING')", (task_id,))
            engine.execute("UPDATE notices SET is_pending=false WHERE task_id=%s AND notice_type='spawn' AND is_pending", (task_id,))
            engine.execute("""INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
                              VALUES (%s,'worker','claim_change',%s,%s)""",
                           (task_id, json.dumps({"task_id":task_id,"event":"release","reason":"human cancel"}), now_epoch()))
            engine.execute("""INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
                              VALUES (%s,'worker','task_cancelled',%s,%s)""",
                           (task_id, json.dumps({"task_id":task_id,"evidence":evidence,"instruction":"surface cancellation, stop work, do not block"}), now_epoch()))
            touch_task(engine, task_id, agent_id or "human")
            record_audit(engine, "task", task_id, f"transition:cancel:human-order:{evidence}", agent_id or "human")
        return _task_or_raise(engine, task_id)
    require_role(engine, agent_id, "plane")
    require_agent_not_paused(engine, agent_id, "transition")
    task = _task_or_raise(engine, task_id)
    _check_plane_scope(engine, agent_id, task)
    require_not_parked(task)
    if task["status"] in ("CANCEL", "DELIVERED"):
        raise ValueError(
            f"task {task_id!r} is {task['status']!r} (terminal); no transition"
        )
    form = _recorded_form(engine, task)
    phases = form.get("phases") or []
    names = [entry.get("phase") for entry in phases]
    if phase is None and to_status is None:
        raise ValueError("transition needs a target phase or a to_status — example: transition(task_id='<task>', phase='review'); cancel: transition(task_id='<task>', to_status='CANCEL', evidence='<human order>')")
    if phase is None:
        # Status-only move: only CANCEL.
        if to_status != "CANCEL":
            raise ValueError(
                f"a status-only move is allowed only for CANCEL, not {to_status!r}"
            )
        if not (evidence or "").strip():
            raise ValueError(
                "cancelling a task needs evidence (the human's order / reason) — example: transition(task_id='<task>', to_status='CANCEL', evidence='<human order>')"
            )
        if not _status_change_legal(engine, task, task["status"], "CANCEL"):
            raise ValueError(
                f"no transition-table row {task['status']!r} -> 'CANCEL'"
            )
        with engine.transaction():
            moved = engine.execute(
                "UPDATE tasks SET status = 'CANCEL', updated_at = %s "
                "WHERE task_id = %s AND status IS NOT DISTINCT FROM %s",
                (now_epoch(), task_id, task["status"]),
            )
            if moved == 0:
                raise ValueError(
                    f"task {task_id!r} moved since this call read it "
                    f"(expected status {task['status']!r}) — re-read and retry"
                )
            _release_holding_claims(engine, task_id, task["phase"])
            touch_task(engine, task_id, agent_id or "plane")
            record_audit(engine, "task", task_id, "transition:cancel",
                         agent_id or "plane")
        return _task_or_raise(engine, task_id)
    target_entry = _phase_entry(form, phase)
    if target_entry is None:
        raise ValueError(
            f"phase {phase!r} is not in form {task['form_id']!r}'s phases"
        )
    if to_status is not None and target_entry.get("status") != to_status:
        raise ValueError(
            f"phase {phase!r} declares status {target_entry.get('status')!r}, "
            f"not {to_status!r}"
        )
    target_status = target_entry.get("status")
    if target_status is None:
        raise ValueError(
            f"phase {phase!r} has no declared status "
            f"(form {task['form_id']!r} predates decision #14)"
        )
    current_index = names.index(task["phase"]) if task["phase"] in names else -1
    # A phase may occur twice in a form (test-result-review occurs after
    # unit-test and again after manual-test, in the feature form). The
    # target is the NEXT occurrence after the current phase; only if there
    # is none does it fall back to the first occurrence (which is then a
    # backward move, refused unless it is the reopen edge). Without this,
    # the second occurrence is unreachable — names.index always resolves
    # the first one. (Phase 8 fix, found by the scenario suite: the
    # feature full-run scenario could not reach the second
    # test-result-review.) The task row stores the phase name, not the
    # occurrence, so a re-move to the same name from the second occurrence
    # is indistinguishable from the advance to it — the gate + artifact
    # checks still run on the leaving phase, so nothing is skipped.
    later = [i for i, name in enumerate(names) if name == phase and i > current_index]
    target_index = later[0] if later else names.index(phase)
    delegation_edge = (
        task["phase"] == "fix-handling" and phase == "adjudication"
    )
    # Form v2 FAIL/backward edges (evidence required, re-routing).
    fail_edges = {
        ("plan-review","plan"),("human-approval","plan"),("human-approval","fix"),
        ("code-review","fix"),("impl","fix"),("section-3-1","fix"),("fix","code-review"),
        ("fix","section-3-1"),("unit-test","fix"),("test-result-review","fix"),
        ("smoke-test","fix"),("manual-test","fix"),("final-review","fix"),
        ("re-scope","plan"),("re-scope","impl"),
    }
    fail_edge = (task["phase"], phase) in fail_edges
    # impl -> fix is a FORWARD skip over code-review (2026-12-30
    # defect): the review is requested while the task pointer is still
    # impl (impl carries the code-review gate), so a recorded FAIL had
    # no legal route. The edge is legal only with evidence AND a
    # recorded FAIL verdict for the leaving phase's gate — it is not a
    # gate skip for an unreviewed or PASSed impl.
    if fail_edge and task["phase"] == "impl" and phase == "fix":
        if not (evidence or "").strip():
            raise ValueError(
                "FAIL edge impl -> fix needs evidence (the recorded "
                "code-review FAIL verdict/finding reference) — legal "
                f"route: transition(task_id={task_id!r}, phase='fix', "
                "evidence='<review FAIL reference>')")
        gate_name = (_phase_entry(form, "impl") or {}).get("gate")
        latest = engine.fetchone(
            """SELECT verdict FROM reviews WHERE task_id = %s
               AND (phase = 'impl' OR phase = %s OR phase = 'code-review')
               AND verdict IS NOT NULL
               ORDER BY review_id DESC LIMIT 1""",
            (task_id, gate_name),
        )
        if latest is None or latest.get("verdict") != "FAIL":
            raise ValueError(
                "cannot leave phase 'impl' for 'fix': no recorded FAIL "
                f"review for gate {gate_name!r} — legal routes: "
                "request_review + record_review the verdict first (FAIL "
                "opens impl -> fix with evidence; PASS opens impl -> "
                "code-review); surface this refusal, never spawn around it")
    if target_index > current_index:
        pass  # forward move (a skip is allowed; the plane justifies it)
    elif target_index < current_index:
        # Backward moves: the reopen edge (DONE -> IN_PROGRESS, CR
        # recorded) and the delegation edge fix-handling -> adjudication
        # (2026-12-24: a review-only task delegated a fix returns to
        # adjudication to re-route; evidence = the delegation order).
        if delegation_edge or fail_edge:
            if not (evidence or "").strip():
                raise ValueError(
                    f"backward/FAIL edge {task['phase']} -> {phase} needs "
                    "evidence (verdict/finding/drift reference) — legal route: "
                    f"transition(task_id={task_id!r}, phase={phase!r}, "
                    "evidence='<verdict or finding reference>'); surface "
                    "this refusal, never work around it") if fail_edge and not delegation_edge else ValueError(
                    "delegation edge fix-handling -> adjudication needs "
                    "evidence (the delegation order) — example: "
                    f"transition(task_id={task_id!r}, phase='adjudication', "
                    "evidence='<human delegation order>')")
        elif not (task["status"] == "DONE" and target_status == "IN_PROGRESS"):
            raise ValueError(
                f"cannot move backward from phase {task['phase']!r} to "
                f"{phase!r} — legal routes: forward transition to a later "
                "phase; reopen edge DONE -> IN_PROGRESS with evidence=<CR>; "
                "delegation edge fix-handling -> adjudication with "
                "evidence=<delegation order>; review-only task delegated a "
                "fix: fill_decision(gate='fix-routing', verdict='self-fix', "
                "release=True), transition to 'fix-handling', worker claims "
                "fix-handling with worktree resource_tokens; stuck claim: "
                "release_claim(claim_id=<id>) / re-token with "
                "resource_tokens=[...]"
            )
        elif not (evidence or "").strip():
            raise ValueError("reopening a DONE task needs evidence (the CR) — example: transition(task_id='<task>', phase='impl', evidence='<CR reference>')")
    else:
        raise ValueError(f"task {task_id!r} is already at phase {phase!r}")
    if not _status_change_legal(engine, task, task["status"], target_status):
        raise ValueError(
            f"status change {task['status']!r} -> {target_status!r} is not a "
            "legal transition-table path"
        )
    artifacts = _required_artifacts_for_phase(engine, task_id, form, task["phase"])
    if delegation_edge or fail_edge:
        artifacts = {"ok": True, "missing": [], "uncheckable": []}
    if not artifacts["ok"]:
        raise ValueError(
            f"cannot leave phase {task['phase']!r}: missing required artifacts: "
            + ", ".join(artifacts["missing"])
            + (
                f"; uncheckable: {', '.join(artifacts['uncheckable'])}"
                if artifacts["uncheckable"] else ""
            )
        )
    gate = _phase_gate_check(engine, task_id, form, task["phase"])
    if delegation_edge or fail_edge:
        gate = {"ok": True, "reason": "delegation/FAIL edge"}
    if not gate["ok"]:
        raise ValueError(f"cannot leave phase {task['phase']!r}: {gate['reason']}")
    with engine.transaction():
        moved = engine.execute(
            "UPDATE tasks SET phase = %s, status = %s, updated_at = %s "
            "WHERE task_id = %s AND phase IS NOT DISTINCT FROM %s "
            "AND status IS NOT DISTINCT FROM %s",
            (phase, target_status, now_epoch(), task_id,
             task["phase"], task["status"]),
        )
        if moved == 0:
            raise ValueError(
                f"task {task_id!r} moved since this call read it "
                f"(expected phase {task['phase']!r}, status "
                f"{task['status']!r}) — re-read and retry"
            )
        _release_holding_claims(engine, task_id, task["phase"])
        touch_task(engine, task_id, agent_id or "plane")
        record_audit(engine, "task", task_id,
                     f"transition:{task['phase']}->{phase}", agent_id or "plane")
    return _task_or_raise(engine, task_id)


# ---------------------------------------------------------------------------
# release_claim (plane-only release / re-token)
# ---------------------------------------------------------------------------


def release_claim(
    engine: Engine,
    claim_id: int,
    resource_tokens: list[str] | None = None,
    reason: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Release or re-token a holding claim (plane-only, audited).

    Without resource_tokens the claim goes RELEASED (the worker's write
    domain ends; a fresh claim may take the phase). With
    resource_tokens the holding claim keeps its status and its tokens
    are replaced in place — the review-only delegated-fix route: a
    claim taken with no worktree domain is re-tokened to the worktree
    instead of deadlocking against a DENIED re-claim. Both emit a
    claim_change notice to the worker.
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    claim_row = engine.fetchone(
        """SELECT claim_id, task_id, worker_id, phase, resource_tokens, status
           FROM claims WHERE claim_id = %s""",
        (claim_id,),
    )
    if claim_row is None:
        raise ValueError(
            f"no such claim: {claim_id} — example: "
            "release_claim(claim_id=42) releases; "
            "release_claim(claim_id=42, resource_tokens=['src/']) re-tokens")
    task = _task_or_raise(engine, claim_row["task_id"])
    _check_plane_scope(engine, agent_id, task)
    if claim_row["status"] not in HOLDING_CLAIM_STATUSES:
        raise ValueError(
            f"claim {claim_id} is {claim_row['status']!r}, not holding "
            f"({'/'.join(HOLDING_CLAIM_STATUSES)}) — nothing to release; "
            "legal route: the worker claims the task's current phase "
            f"({task['phase']!r}) fresh")
    tokens = [str(t).strip() for t in (resource_tokens or []) if str(t).strip()]
    previous = parse_json(claim_row.get("resource_tokens")) or []
    with engine.transaction():
        if tokens:
            engine.execute(
                "UPDATE claims SET resource_tokens = %s WHERE claim_id = %s",
                (json.dumps(tokens), claim_id),
            )
            action, event, status = "claim:retoken", "token_change", claim_row["status"]
        else:
            engine.execute(
                "UPDATE claims SET status = 'RELEASED' WHERE claim_id = %s",
                (claim_id,),
            )
            action, event, status = "claim:release", "release", "RELEASED"
        touch_task(engine, claim_row["task_id"], agent_id or "plane")
        record_audit(engine, "claim", str(claim_id), action,
                     agent_id or "plane")
        claim_change_notice(
            engine, event, task_id=claim_row["task_id"], claim_id=claim_id,
            worker_id=claim_row["worker_id"], phase=claim_row["phase"],
            status=status, recipient_role="worker",
            resource_tokens=tokens or list(previous),
            previous_tokens=list(previous), reason=reason,
        )
    return {
        "claim_id": claim_id, "task_id": claim_row["task_id"],
        "worker_id": claim_row["worker_id"], "phase": claim_row["phase"],
        "status": status,
        "resource_tokens": tokens or list(previous),
        "released": not tokens, "retokened": bool(tokens),
    }


# ---------------------------------------------------------------------------
# request_review
# ---------------------------------------------------------------------------


def request_review(
    engine: Engine,
    task_id: str,
    phase: str,
    reviewer: str | None = None,
    agent_id: str | None = None,
    base_commit: str | None = None,
    head_commit: str | None = None,
    step_id: str | None = None,
    previous_review_id: int | None = None,
    human_order: bool = False,
) -> dict[str, Any]:
    """Reserve a review-subagent assignment (plane-only).

    Workers never dispatch plan-review, §3.1, or test-result-review — the
    plane-only role check enforces that. The slot is a reviews row with a
    NULL verdict and author = the requesting plane. The plane dispatches
    its harness-native review-subagent, then records the returned verdict
    with record_review and the subagent run_id. A review_subagent_assignment
    notice goes to the plane and carries review_id/anchors.
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    task = _task_or_raise(engine, task_id)
    _check_plane_scope(engine, agent_id, task)
    require_not_parked(task)
    form = _recorded_form(engine, task)
    entry = _phase_entry(form, phase)
    if entry is None:
        raise ValueError(
            f"phase {phase!r} is not in form {task['form_id']!r}'s phases"
        )
    actor = entry.get("actor") or ("review-subagent" if phase in {
        "plan-review","section-3-1","code-review","test-result-review",
        "final-review","review-pass-1"} else None)
    if actor != "review-subagent" and not human_order:
        raise ValueError(
            f"phase {phase!r} actor is {actor!r}, not 'review-subagent'; "
            "request_review on a non-review phase is refused — legal routes: "
            "request review at a review-subagent phase, or human-ordered "
            "mid-run review request_review(..., human_order=True) on the "
            "human's explicit order (audited)")
    if task.get("form_version",0) >= 2 and not (base_commit and head_commit):
        raise ValueError("review-subagent assignment needs diff anchor base_commit and head_commit — example: request_review(task_id='<task>', phase='code-review', base_commit='<last reviewed/base sha>', head_commit='<head sha>')")
    with engine.transaction():
        slot = engine.fetchone(
            """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings,
                                    author, created_at, base_commit, head_commit,
                                    step_id, previous_review_id)
               VALUES (%s, %s, %s, NULL, '[]', %s, %s, %s, %s, %s, %s)
               RETURNING review_id""",
            (task_id, phase, reviewer, agent_id or "plane", now_epoch(),
             base_commit, head_commit, step_id, previous_review_id),
        )
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
               VALUES (%s, 'plane', 'review_subagent_assignment', %s, %s)""",
            (task_id, json.dumps({"task_id": task_id, "phase": phase,
                                  "review_id": slot["review_id"], "actor":"review-subagent",
                                  "base_commit":base_commit,"head_commit":head_commit,
                                  "step_id":step_id}), now_epoch()),
        )
        touch_task(engine, task_id, agent_id or "plane")
        record_audit(engine, "task", task_id, f"request_review:{phase}" + (":human_order" if human_order else ""),
                     agent_id or "plane")
    return {"review_id": slot["review_id"], "task_id": task_id, "phase": phase,
            "reviewer": reviewer, "actor":"review-subagent", "verdict": None,
            "base_commit":base_commit,"head_commit":head_commit,"step_id":step_id}


# ---------------------------------------------------------------------------
# prepare_delivery
# ---------------------------------------------------------------------------


def _commit_list(engine: Engine, task_id: str, name: str) -> list[str]:
    """The commit SHAs recorded under an artifact name (JSON array in content_ref)."""
    row = engine.fetchone(
        "SELECT content_ref FROM artifacts WHERE task_id = %s AND name = %s "
        "ORDER BY artifact_id DESC LIMIT 1",
        (task_id, name),
    )
    if row is None or not row.get("content_ref"):
        return []
    try:
        value = json.loads(row["content_ref"])
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def prepare_delivery(
    engine: Engine, task_id: str, agent_id: str | None = None
) -> dict[str, Any]:
    """Compute the cherry-pick list and run the §3.3 pre-flight (plane-only).

    The task must be DONE. Pre-flight: (1) a human-review PASS decision is
    present; (2) deferred review items are individually waived/covered —
    in Phase 3 there is no waiver mechanism yet (it lands with fill_decision,
    Phase 5), so any DEFER finding fails the pre-flight and is listed;
    (3) the impl commits are recorded (via submit_artifact, Phase 4) — the
    list is the impl SHAs minus the TEST_ SHAs, from DB state. The human's
    one decision (fill_decision, Phase 5) binds to the exact list returned
    here; the list is recorded in the audit trail.
    """
    use_actor(agent_id or "plane")
    require_role(engine, agent_id, "plane")
    task = _task_or_raise(engine, task_id)
    _check_plane_scope(engine, agent_id, task)
    if task["status"] != "DONE":
        raise ValueError(
            f"task {task_id!r} is {task['status']!r}, not DONE; "
            "delivery is prepared from DONE"
        )
    verdict = engine.fetchone(
        """SELECT 1 AS ok FROM decisions WHERE task_id = %s
           AND gate = 'human-review' AND verdict = 'PASS'
           AND status IN ('RELEASED', 'CONSUMED')""",
        (task_id,),
    )
    deferred: list[dict[str, Any]] = []
    covered: list[dict[str, Any]] = []
    for review in engine.fetchall(
        "SELECT review_id, findings FROM reviews WHERE task_id = %s", (task_id,)
    ):
        for index, finding in enumerate(parse_json(review.get("findings")) or []):
            if isinstance(finding, dict) and finding.get("verdict") == "DEFER":
                finding_ref = (
                    str(finding["finding"])
                    if finding.get("finding") else str(index)
                )
                item = {"review_id": review["review_id"],
                        "finding": finding, "finding_ref": finding_ref}
                # Phase 5: a deferred item is covered by a RELEASED /
                # CONSUMED waiver decision for that one finding
                # (gate "waive:<review_id>:<finding>", verdict WAIVE).
                if defer_covered(engine, task_id, review["review_id"], finding_ref):
                    covered.append(item)
                else:
                    deferred.append(item)
    impl_shas = _commit_list(engine, task_id, "impl-commits")
    test_shas = set(_commit_list(engine, task_id, "TEST_-commits")) | set(_commit_list(engine, task_id, "test-commits"))
    cherry_pick = [sha for sha in impl_shas if sha not in test_shas]
    preflight = {
        "human_review_pass": verdict is not None,
        "deferred_items": deferred,
        "deferred_waived": covered,
        "deferred_covered": not deferred,
        "impl_commits_recorded": len(impl_shas),
        "ok": verdict is not None and not deferred and bool(impl_shas),
    }
    if not preflight["ok"]:
        reasons = []
        if verdict is None:
            reasons.append("no human-review PASS decision recorded")
        if deferred:
            reasons.append(f"{len(deferred)} deferred item(s) not waived/covered")
        if not impl_shas:
            reasons.append("no impl commits recorded (submit them via submit_artifact)")
        raise ValueError(f"pre-flight failed for task {task_id!r}: " + "; ".join(reasons))
    with engine.transaction():
        record_audit(
            engine, "task", task_id,
            f"prepare_delivery:{len(cherry_pick)} commits", agent_id or "plane",
        )
    return {"task_id": task_id, "status": task["status"], "preflight": preflight,
            "cherry_pick": cherry_pick,
            "test_commits_excluded": sorted(test_shas)}
