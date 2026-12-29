"""Human / UI tools — the human decides, the app enforces the release machine.

Design (§5.4, feature 14): the release machine is a state machine in the
app: fill_decision (HELD) -> human action in the UI (RELEASED, with expiry
+ re-check before execution) -> worker ack (CONSUMED). The plane never
interprets release — it reads the state. v7 rule (user, 2026-12-07): the
app acts only on an explicit UI Submit or explicit human confirmation; no
inferred release from a natural confirm.

The board's gate form Submit is fill+release in one step (fill_decision
with release=True, one transaction). A decision filled without release
stays HELD until the human releases it explicitly (release_decision).
A HELD decision does not satisfy a gate — transition's gate check and
prepare_delivery's pre-flight only accept RELEASED / CONSUMED decisions
(the tightening lives in plane.py; this module is the write side).

Role enforcement: fill_decision / release_decision are plane-only on the
MCP side. The human acts through the board, which calls these functions
as an unregistered caller — and an unregistered caller counts as the plane
(roles.require_role). A worker may never fill or release a human gate
decision (it would pass its own gate).

Waiver convention (implementation choice inside the decided contract):
a deferred review finding is waived individually by a decision whose gate
is "waive:<review_id>:<finding>" and whose verdict is WAIVE, where
<finding> is the finding's "finding" value (e.g. "F1") or its index in the
findings list. prepare_delivery treats such a RELEASED / CONSUMED decision
as covering that one finding (design: "deferred items individually
waived/covered"). The gate is not in any form's gates[] — it is the
waiver's own address, validated against the review row, not the form.
"""

from __future__ import annotations

import json
import re
from typing import Any

from workflow_app.audit import record_audit
from workflow_app.db import (
    Engine, epoch_to_iso, iso_to_epoch, now_epoch, parse_json,
    parse_json_fields, serialise_row, use_actor,
)
from workflow_app.notices import emit_notice
from workflow_app.stale import adjudicated_status_update, touch_task
from workflow_app.roles import (
    REVIEWER_ROLE_REFUSAL,
    _ladder_value,
    agent_live,
    require_role,
)

# Release states (design §5.4).
DECISION_STATUSES = ("HELD", "RELEASED", "CONSUMED")

# Gate names that are not in any form's gates[] but are real gates: the
# transition table's human-order gate (cancel is human-ordered).
NON_FORM_GATES = ("human-order",)

# A waiver decision's gate: "waive:<review_id>:<finding>".
WAIVE_GATE_PREFIX = "waive:"

# Directive scoping: a directive riding a gate
# decision is a duty for ONE named executor. The plane's phase pointer is
# plane-side state — a worker-facing directive that anchors the duty to a
# phase the worker cannot claim (plan-review) made the worker claim that
# phase to discharge it. Worker-claimable phases are the execution phases;
# review/approval/terminal phases belong to the plane (its
# review-subagent) / human seats. A directive executor may name
# 'review-subagent': it resolves to the plane (the subagent has no
# inbox of its own; the plane dispatches it and calls record_review).
# executor='reviewer' is refused by name — there is no reviewer role.
DIRECTIVE_EXECUTOR_ROLES = ("plane", "worker", "review-subagent",
                            "scoper", "helper", "human")
WORKER_CLAIMABLE_PHASES = frozenset({
    "intake", "charter", "plan", "impl", "fix", "unit-test",
    "manual-test", "review-pass-1", "fix-handling",
})
REVIEW_PHASES = frozenset({
    "plan-review", "section-3-1", "test-result-review", "final-review",
    "review-pass-1",
})


def _worker_claimable_phases(form: dict[str, Any]) -> frozenset[str]:
    """Worker-claimable phases for the recorded form.

    Form v2+ records the actor per phase (feature v4: intake/charter are
    plane-owned, so worker directives cannot anchor there). Legacy forms
    without actors fall back to the static list.
    """
    entries = form.get("phases") or []
    if any(entry.get("actor") for entry in entries):
        return frozenset(
            entry.get("phase") for entry in entries
            if entry.get("actor") == "worker"
        )
    return WORKER_CLAIMABLE_PHASES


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


def _recorded_form(engine: Engine, task: dict[str, Any]) -> dict[str, Any]:
    """The task's recorded form version — never the registry's latest."""
    row = engine.fetchone(
        """SELECT form_id, form_version, phases, gates, artifacts
           FROM forms WHERE form_id = %s AND form_version = %s""",
        (task["form_id"], task["form_version"]),
    )
    if row is None:
        raise ValueError(
            f"no such form: {task['form_id']!r} (version {task['form_version']})"
        )
    # The form's JSON columns are stored as TEXT (design §3.1): parse them
    # back into lists at the fetch site.
    return parse_json_fields(row, "phases", "gates", "artifacts")


def _parse_waive_gate(gate: str) -> tuple[int, str] | None:
    """Parse "waive:<review_id>:<finding>" into (review_id, finding), or None."""
    if not gate.startswith(WAIVE_GATE_PREFIX):
        return None
    rest = gate[len(WAIVE_GATE_PREFIX):]
    review_id, sep, finding = rest.partition(":")
    if not sep or not finding:
        return None
    try:
        return int(review_id), finding
    except ValueError:
        return None


def _finding_ref(finding: Any, index: int) -> str:
    """A finding's reference: its "finding" value (e.g. "F1"), else its index."""
    if isinstance(finding, dict) and finding.get("finding"):
        return str(finding["finding"])
    return str(index)


def _waiver_finding(engine: Engine, task_id: str, gate: str) -> dict[str, Any]:
    """Validate a waiver gate against the review row; return the finding.

    The gate must name a review of this task and a finding in it whose
    verdict is DEFER — a waiver only covers a deferred finding.
    """
    parsed = _parse_waive_gate(gate)
    if parsed is None:
        raise ValueError(
            f"gate {gate!r} is not a waiver gate (expected 'waive:<review_id>:<finding>')"
        )
    review_id, finding_ref = parsed
    review = engine.fetchone(
        """SELECT review_id, task_id, findings FROM reviews WHERE review_id = %s""",
        (review_id,),
    )
    if review is None:
        raise ValueError(f"no such review slot: {review_id}")
    if review["task_id"] != task_id:
        raise ValueError(
            f"review {review_id} belongs to task {review['task_id']!r}, "
            f"not {task_id!r}"
        )
    for index, finding in enumerate(parse_json(review.get("findings")) or []):
        if isinstance(finding, dict) and finding.get("verdict") == "DEFER":
            if _finding_ref(finding, index) == finding_ref:
                return {"review_id": review_id, "finding_ref": finding_ref,
                        "finding": finding}
    raise ValueError(
        f"no DEFER finding {finding_ref!r} in review {review_id}"
    )


def defer_covered(engine: Engine, task_id: str, review_id: int, finding_ref: str) -> bool:
    """A deferred finding is covered by a RELEASED / CONSUMED waiver decision.

    Read by prepare_delivery (plane.py). A HELD waiver does not cover —
    the human must release it explicitly.
    """
    row = engine.fetchone(
        """SELECT 1 AS ok FROM decisions WHERE task_id = %s AND gate = %s
           AND verdict = 'WAIVE' AND status IN ('RELEASED', 'CONSUMED')""",
        (task_id, f"{WAIVE_GATE_PREFIX}{review_id}:{finding_ref}"),
    )
    return row is not None

def _directive_example(task_id: str, gate: str, verdict: str) -> str:
    return (
        f"fill_decision(task_id={task_id!r}, gate={gate!r}, "
        f"verdict={verdict!r}, directive='worker: <duty in a "
        "worker-claimable phase>', executor='worker', release=True)")


def _resolve_directive_executor(
    engine: Engine, task: dict[str, Any], gate: str, verdict: str,
    directive: str, executor: str | None, routed_to: str | None,
) -> tuple[str, str]:
    """(executor_role, executor_label) for a directive — never unnamed.

    Executor comes from the explicit executor param (a role name or an
    agent_id), else routed_to (the fix-routing worker), else an explicit
    role prefix in the directive text ("worker: ...", "executor=plane").
    A duty-bound agent executes directive text literally; an unnamed
    executor means every reader assumes the duty is theirs.
    """
    if executor is not None and str(executor).strip():
        label = str(executor).strip()
        if label.lower() == "reviewer":
            raise ValueError(
                "directive executor 'reviewer' is refused: "
                + REVIEWER_ROLE_REFUSAL
                + " — name executor='review-subagent' (resolves to the "
                "plane) or executor='plane'")
        if label.lower() == "review-subagent":
            return "plane", "review-subagent"
        if label.lower() in DIRECTIVE_EXECUTOR_ROLES:
            return label.lower(), label.lower()
        agent = engine.fetchone(
            "SELECT role FROM agents WHERE agent_id = %s", (label,))
        if agent is not None and agent.get("role"):
            if str(agent["role"]).lower() == "reviewer":
                raise ValueError(
                    f"directive executor {label!r} is a legacy reviewer "
                    "row: " + REVIEWER_ROLE_REFUSAL
                    + " — name executor='review-subagent' or 'plane'")
            return str(agent["role"]).lower(), label
        raise ValueError(
            f"directive executor {label!r} is not a role "
            f"{DIRECTIVE_EXECUTOR_ROLES} or a declared agent_id — name "
            "the executor explicitly; example: "
            + _directive_example(task["task_id"], gate, verdict))
    if routed_to:
        return "worker", routed_to
    if re.match(r"\s*(?:executor\s*[:=]\s*)?reviewer\s*(?::|—|-)\s+",
                directive, re.IGNORECASE):
        raise ValueError(
            "directive executor 'reviewer' is refused: "
            + REVIEWER_ROLE_REFUSAL
            + " — prefix the directive 'review-subagent:' (resolves to "
            "the plane) or 'plane:'")
    match = re.match(
        r"\s*(?:executor\s*[:=]\s*)?(plane|worker|review-subagent|scoper|helper|human)"
        r"\s*(?::|—|-)\s+", directive, re.IGNORECASE)
    if match:
        named = match.group(1).lower()
        if named == "review-subagent":
            return "plane", "review-subagent"
        return named, named
    raise ValueError(
        "directive executor is unnamed — a directive riding a gate "
        "decision must name who executes it (executor='<role or "
        "agent_id>', routed_to='<worker agent_id>', or a 'worker: ...' "
        "prefix); an unnamed duty is executed literally by whichever "
        "agent reads it. Example: "
        + _directive_example(task["task_id"], gate, verdict))


def _directive_phase_mentions(form: dict[str, Any], directive: str) -> list[str]:
    """Form phases named in the directive text (hyphen or space form)."""
    mentions: list[str] = []
    for entry in form.get("phases") or []:
        phase = entry.get("phase")
        if not phase or phase in mentions:
            continue
        variants = {phase, phase.replace("-", " ")}
        if any(re.search(r"(?<![\w-])" + re.escape(v) + r"(?![\w-])",
                         directive, re.IGNORECASE) for v in variants):
            mentions.append(phase)
    return mentions


def _validate_directive_artifact_state(
    engine: Engine, task: dict[str, Any], form: dict[str, Any],
    directive: str,
) -> list[str]:
    """Refuse a directive whose artifact-state claim is already stale.

    Decision 208 directed "re-submit INLINE" for artifacts converted to
    inline 49 minutes earlier. Clear stale claims refuse (the duty is
    already discharged — re-read state and fill the verdict without the
    directive); partial staleness warns.
    """
    warnings: list[str] = []
    lower = directive.lower()
    wants_inline = bool(re.search(
        r"(re-?submit|convert|replace|update|rewrite).{0,80}?\binline\b"
        r"|\binline\b.{0,80}?(re-?submit|convert|replace|update|rewrite)",
        lower))
    claims_path = bool(re.search(
        r"path-ref|file[- ]path|not inline|still (a )?path", lower))
    claims_missing = bool(re.search(
        r"\b(missing|not submitted|absent|no artifact)\b", lower))
    if not (wants_inline or claims_path or claims_missing):
        return warnings
    declared = [a.get("name") for a in form.get("artifacts") or []
                if a.get("name") and a.get("kind") == "document"]
    named = [name for name in declared
             if re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w.-])",
                          directive, re.IGNORECASE)]
    rows = engine.fetchall(
        """SELECT name, content_ref FROM artifacts WHERE task_id = %s
           ORDER BY artifact_id""", (task["task_id"],))
    latest: dict[str, str] = {}
    for row in rows:
        latest[row["name"]] = str(row.get("content_ref") or "")
    targets = named or [name for name in declared if name in latest]
    if claims_missing and named:
        present = [name for name in named if latest.get(name)]
        if len(present) == len(named):
            raise ValueError(
                f"directive artifact state is stale: {present} already "
                "submitted — re-read current artifact state and fill the "
                "verdict without the stale directive (or name the duty "
                "that actually remains, with its executor)")
        if present:
            warnings.append(
                f"directive claims missing artifacts but {present} "
                "already submitted; only the rest remain")
    if wants_inline or claims_path:
        inline = [name for name in targets
                  if "\n" in latest.get(name, "")]
        path_ref = [name for name in targets
                    if latest.get(name) and "\n" not in latest[name]
                    and not latest[name].lstrip().startswith("[")]
        if targets and inline and not path_ref:
            raise ValueError(
                f"directive artifact state is stale: {inline} already "
                "inline in the DB — the re-submit-inline duty is already "
                "discharged; re-read current artifact state and fill the "
                "verdict without the stale directive")
        if inline and path_ref:
            warnings.append(
                f"directive is partly stale: {inline} already inline; "
                f"only {path_ref} still path-ref")
        if not targets:
            warnings.append(
                "directive claims artifact state but no document "
                "artifact rows exist to verify it against")
    return warnings


def _validate_directive(
    engine: Engine, task: dict[str, Any], gate: str, verdict: str,
    directive: str | None, executor: str | None,
    directive_phase: str | None, routed_to: str | None,
) -> dict[str, Any] | None:
    """Validate + scope a gate-decision directive; None when no directive.

    Returns {directive, executor, executor_role, directive_phase,
    recipient_role, warnings}. The inbox entry goes to the executor's
    role only — a plane/human duty never lands in the worker inbox, and
    a worker directive may not carry the plane's phase pointer.
    """
    if directive is None or not str(directive).strip():
        if executor is not None or directive_phase is not None:
            raise ValueError(
                "executor/directive_phase without a directive — pass "
                "directive='<executor duty>' or drop them; example: "
                + _directive_example(task["task_id"], gate, verdict))
        return None
    text = str(directive).strip()
    role, label = _resolve_directive_executor(
        engine, task, gate, verdict, text, executor, routed_to)
    form = _recorded_form(engine, task)
    form_phases = [e.get("phase") for e in form.get("phases") or []]
    warnings: list[str] = []
    anchored = list(_directive_phase_mentions(form, text))
    if directive_phase is not None:
        if directive_phase not in form_phases:
            raise ValueError(
                f"directive_phase {directive_phase!r} is not a phase of "
                f"form {task['form_id']!r} {form_phases} — name the "
                "executor's claimable phase, or keep the plane pointer "
                "plane-side and omit directive_phase")
        if directive_phase not in anchored:
            anchored.append(directive_phase)
    if role == "worker":
        claimable = _worker_claimable_phases(form)
        unclaimable = [p for p in anchored
                       if p not in claimable]
        if unclaimable:
            raise ValueError(
                f"directive anchors a worker duty to phase(s) "
                f"{unclaimable} the worker cannot claim — the phase "
                "pointer is plane-side state and must not ride the "
                "worker-facing instruction (the worker "
                "claimed plan-review to discharge exactly such a "
                "directive). Legal routes: rewrite the directive as "
                "the worker duty in a worker-claimable phase "
                f"{sorted(claimable)} (executor='worker'), "
                "or address the pointer duty to its owner "
                "(executor='plane' / 'review-subagent') so it never lands in "
                "the worker inbox; example: "
                + _directive_example(task["task_id"], gate, verdict))
        future = [p for p in anchored if p != task.get("phase")]
        if future:
            warnings.append(
                f"directive phase(s) {future} are not the task's "
                f"current pointer {task.get('phase')!r}; the plane "
                "must transition before the worker can claim there")
    elif label == "review-subagent":
        off_seat = [p for p in anchored if p not in REVIEW_PHASES]
        if off_seat:
            raise ValueError(
                f"directive anchors a review-subagent duty to phase(s) "
                f"{off_seat} outside the review seat "
                f"{sorted(REVIEW_PHASES)} — the review-subagent is the "
                "plane's subagent for a review phase and never claims; "
                "address execution duties to executor='worker' and "
                "pointer duties to executor='plane'")
    warnings.extend(_validate_directive_artifact_state(
        engine, task, form, text))
    recipient = role if role in ("worker", "plane",
                                  "scoper", "helper") else "plane"
    return {
        "directive": text,
        "executor": label,
        "executor_role": role,
        "directive_phase": directive_phase,
        "recipient_role": recipient,
        "warnings": warnings,
    }


def _validate_gate_and_verdict(
    engine: Engine, task: dict[str, Any], gate: str, verdict: str
) -> None:
    """The gate must be a gate the task's form declares (with a verdict it
    declares), a waiver gate naming a DEFER finding, or "human-order"."""
    if not (gate or "").strip():
        raise ValueError("fill_decision needs a gate — gate is a form gates[] name; example: fill_decision(task_id='<task>', gate='charter', verdict='APPROVE', release=True)")
    if not (verdict or "").strip():
        raise ValueError("fill_decision needs a verdict — one of the gate's declared verdicts; example: fill_decision(task_id='<task>', gate='charter', verdict='APPROVE', release=True)")
    if gate.startswith(WAIVE_GATE_PREFIX):
        if verdict != "WAIVE":
            raise ValueError(
                f"a waiver decision's verdict must be WAIVE, not {verdict!r}"
            )
        _waiver_finding(engine, task["task_id"], gate)
        return
    if gate in NON_FORM_GATES:
        return
    form = _recorded_form(engine, task)
    declared = next(
        (item for item in form.get("gates") or [] if item.get("gate") == gate),
        None,
    )
    if declared is None:
        raise ValueError(
            f"gate {gate!r} is not declared in form {task['form_id']!r}'s "
            "gates[] (and is not a waiver gate or 'human-order')"
        )
    verdicts = declared.get("verdicts") or []
    if verdicts and verdict not in verdicts:
        raise ValueError(
            f"gate {gate!r} declares verdicts {verdicts}, not {verdict!r}"
        )


def _parse_expires_at(expires_at: str | None) -> int | None:
    """An ISO timestamp as epoch seconds (design §3.1), or None.

    A past expiry is refused by release, not here. A naive timestamp is
    read as UTC.
    """
    if expires_at is None or not str(expires_at).strip():
        return None
    text = str(expires_at).strip()
    try:
        return iso_to_epoch(text)
    except ValueError:
        raise ValueError(
            f"expires_at must be an ISO timestamp, got {expires_at!r}; example: expires_at='2026-12-22T09:00:00+07:00'"
        ) from None


def _linked_inbox(engine: Engine, decision_id: int) -> dict[str, Any] | None:
    """The inbox entry fill_decision created for this decision, if any.

    The inbox body is stored as TEXT JSON (design §3.1): fetch the
    gate-decision entries and match decision_id in Python.
    """
    for row in engine.fetchall(
        """SELECT inbox_id, status, body FROM inbox
           WHERE message_type = 'gate_decision'
           ORDER BY inbox_id DESC""",
    ):
        body = parse_json(row.get("body")) or {}
        if isinstance(body, dict) and body.get("decision_id") == decision_id:
            return row
    return None


def _release_row(
    engine: Engine, decision: dict[str, Any], agent_id: str | None
) -> dict[str, Any]:
    """Flip a HELD decision (and its linked inbox entry) to RELEASED.

    Expiry + re-check before execution: an expired decision is refused;
    a task in a terminal status is refused; a decision superseded by a
    newer decision for the same task + gate is refused. Caller holds the
    transaction.
    """
    decision_id = decision["decision_id"]
    if decision["status"] != "HELD":
        raise ValueError(
            f"decision {decision_id} is {decision['status']!r}, not HELD — "
            "only a HELD decision can be released"
        )
    expires_at = decision.get("expires_at")
    if expires_at is not None:
        if expires_at < now_epoch():
            raise ValueError(
                f"decision {decision_id} expired at {epoch_to_iso(expires_at)} — "
                "a stale approval cannot be released; fill a fresh decision"
            )
    task = _task_or_raise(engine, decision["task_id"])
    if task["status"] in ("CANCEL", "DELIVERED"):
        raise ValueError(
            f"task {decision['task_id']!r} is {task['status']!r} (terminal); "
            "its decisions are no longer releasable"
        )
    newer = engine.fetchone(
        """SELECT decision_id FROM decisions
           WHERE task_id = %s AND gate = %s AND decision_id > %s
           ORDER BY decision_id DESC LIMIT 1""",
        (decision["task_id"], decision["gate"], decision_id),
    )
    if newer is not None:
        raise ValueError(
            f"decision {decision_id} is superseded by decision "
            f"{newer['decision_id']} for the same task + gate — release the "
            "newer one instead"
        )
    engine.execute(
        "UPDATE decisions SET status = 'RELEASED' WHERE decision_id = %s",
        (decision_id,),
    )
    linked = _linked_inbox(engine, decision_id)
    if linked is not None and linked["status"] == "HELD":
        engine.execute(
            "UPDATE inbox SET status = 'RELEASED' WHERE inbox_id = %s",
            (linked["inbox_id"],),
        )
    record_audit(engine, "decision", str(decision_id), "decision:release",
                 agent_id or "human")
    # A released human gate is an adjudication: the task returns to its
    # phase-declared work status (fix-routing, human-review, ...). Same
    # no-op rule as the review verdict leg — a review phase's wait is
    # ended by the leaving transition, not here.
    adjudicated_status_update(engine, decision["task_id"],
                              agent_id or "human", via="gate")
    # Gate-release signal (B6): the plane learns the gate opened from a
    # pending notice (wake-gate / Codex queue), not by re-reading the
    # decision row on its next tick. The worker's signal stays its
    # RELEASED gate_decision inbox entry.
    emit_notice(engine, decision["task_id"], "plane", "gate_released", {
        "task_id": decision["task_id"],
        "decision_id": decision_id,
        "gate": decision["gate"],
        "verdict": decision["verdict"],
        "status": "RELEASED",
    })
    row = engine.fetchone(
        """SELECT decision_id, task_id, gate, verdict, decided_by, status,
                  expires_at, created_at FROM decisions WHERE decision_id = %s""",
        (decision_id,),
    )
    assert row is not None
    return _serialise(row)


# ---------------------------------------------------------------------------
# fill_decision / release_decision
# ---------------------------------------------------------------------------


def _validate_close_seam(
    engine: Engine, task: dict[str, Any], gate: str, verdict: str
) -> None:
    """The fill-seam of a test-result-review verdict.

    Recording test-result-review PASS/WAIVE on smoke-test is the moment
    the plane claims the campaign's products exist — so the products
    must be on the table BEFORE the verdict is recorded. Refuses the
    fill (fail-closed) when the evidence doc set is incomplete unless
    the human WAIVEd the campaign (a waived campaign has no products by
    definition). This seam refuses a PASS with zero evidence behind it.
    """
    from workflow_app import closeproof  # local import: avoid cycle

    if gate != "test-result-review" or task.get("phase") != "smoke-test":
        return
    if verdict not in ("PASS", "WAIVE"):
        return
    camp = engine.fetchone(
        """SELECT 1 AS ok FROM decisions
           WHERE task_id = %s
             AND gate IN ('manual-test-question','smoke-test-question')
             AND verdict = 'CAMPAIGN'
             AND status IN ('RELEASED','CONSUMED')""",
        (task["task_id"],),
    )
    if camp is None:
        # No campaign ran (waived or not yet asked): no products exist,
        # nothing to demand — the gate verdict itself records the waiver.
        return
    form = _recorded_form(engine, task)
    docs = closeproof.close_doc_set(engine, task["task_id"], form, "smoke-test")
    if docs["missing"]:
        names = ", ".join(docs["missing"])
        raise ValueError(
            f"cannot record test-result-review {verdict} on smoke-test: "
            f"evidence document(s) missing: {names} — the verdict attests "
            "the campaign's products; submit the full evidence doc set "
            "(submit_artifact) before filling this gate. If the campaign "
            "is waived, the smoke-test-question WAIVE decision satisfies "
            "the close without evidence."
        )


def fill_decision(
    engine: Engine,
    task_id: str,
    gate: str,
    verdict: str,
    decided_by: str | None = None,
    expires_at: str | None = None,
    release: bool = False,
    agent_id: str | None = None,
    routed_to: str | None = None,
    directive: str | None = None,
    executor: str | None = None,
    directive_phase: str | None = None,
) -> dict[str, Any]:
    """Fill a human gate decision (plane-only on the MCP side).

    directive/executor/directive_phase: an optional duty riding the
    decision, scoped to ONE named executor. Validation refuses an
    unnamed executor, a worker duty anchored to a phase the worker
    cannot claim (the plane pointer stays plane-side),
    a review-subagent duty outside the review seat, and a stale artifact-state
    claim (already-inline / already-submitted). The gate_decision inbox
    entry goes to the executor's role only; without a directive it
    keeps the legacy worker recipient. Warnings (partial staleness,
    future claimable phase) return to the caller, never to the inbox.

    routed_to (fix-routing): the worker agent_id the fix is routed to.
    It must be live by the shared verdict (fresh heartbeat/worklog or a
    live harness process) — routing to a dead worker is refused by name
    (2026-12-24: decision routed to a session dead since the pause
    wind-down; a different session fixed under the wrong claim).

    The decision is recorded HELD, and the worker is notified with a HELD
    inbox entry (message_type "gate_decision") — the worker reads it only
    once it is RELEASED (ack_decision refuses a HELD entry). With
    release=True the decision is filled AND released in one transaction:
    the board's gate form Submit (fill+release in one step, on explicit
    Submit only — no autosave, no inferred release).
    """
    use_actor(agent_id or "human")
    require_role(engine, agent_id, "plane")
    task = _task_or_raise(engine, task_id)
    _validate_gate_and_verdict(engine, task, gate, verdict)
    _validate_close_seam(engine, task, gate, verdict)
    scoped = _validate_directive(engine, task, gate, verdict, directive,
                                  executor, directive_phase, routed_to)
    if routed_to is not None:
        stale_after = _ladder_value(engine, "stale_after", 30)
        agent = engine.fetchone(
            """SELECT a.pid, a.harness, a.node_id, a.last_heartbeat,
                      (SELECT MAX(w.created_at) FROM worklog w
                       WHERE w.agent_id = a.agent_id) AS last_worklog
               FROM agents a WHERE a.agent_id = %s""",
            (routed_to,))
        fresh = agent_live(
            agent, now=now_epoch(), stale_after=stale_after,
            worklog_at=agent.get("last_worklog") if agent is not None else None,
        )
        if not fresh:
            raise ValueError(
                f"routed_to worker {routed_to!r} has no fresh heartbeat, "
                f"worklog, or live process (dead, unknown, or stale over "
                f"{stale_after} min) — "
                "routing a fix to a dead worker stalls the task. Legal "
                "routes: route to a live worker "
                "(fill_decision(gate='fix-routing', verdict='routed', "
                "routed_to='<live worker agent_id>', release=True)), or "
                "spawn(role='worker', task_id='<task>', phase='<fix phase>') "
                "a fresh worker first, then route to it once declared")
    expiry = _parse_expires_at(expires_at)
    with engine.transaction():
        row = engine.fetchone(
            """INSERT INTO decisions (task_id, gate, verdict, decided_by, expires_at, status, phase, filled_by, created_at)
               VALUES (%s, %s, %s, %s, %s, 'HELD', %s, %s, %s)
               RETURNING decision_id, task_id, gate, verdict, decided_by, status,
                         expires_at, phase, author, filled_by, created_at""",
            (task_id, gate, verdict, decided_by or "human", expiry,
             task.get("phase"), decided_by or "human", now_epoch()),
        )
        assert row is not None
        recipient_role = scoped["recipient_role"] if scoped else "worker"
        body: dict[str, Any] = {"decision_id": row["decision_id"],
                                "gate": gate, "verdict": verdict,
                                "routed_to": routed_to}
        if scoped:
            # Executor-scoped: the duty + its owner only. No task phase
            # pointer rides a worker-facing directive.
            body.update({"directive": scoped["directive"],
                         "executor": scoped["executor"],
                         "executor_role": scoped["executor_role"],
                         "directive_phase": scoped["directive_phase"]})
        engine.execute(
            """INSERT INTO inbox (task_id, sender, recipient_role, message_type, body, status, created_at)
               VALUES (%s, %s, %s, 'gate_decision', %s, 'HELD', %s)""",
            (task_id, decided_by or "human", recipient_role,
             json.dumps(body), now_epoch()),
        )
        # A human decision action is a touch (design §5.8): it stamps
        # last_action_at and resumes a parked task.
        touch_task(engine, task_id, agent_id or "human")
        record_audit(engine, "decision", str(row["decision_id"]), "decision:fill",
                     agent_id or "human")
        if release:
            # The raw row (expires_at as epoch seconds) — _release_row
            # compares it against now_epoch() and returns the serialised
            # row itself.
            result = _release_row(engine, row, agent_id)
        else:
            result = _serialise(row)
    if scoped:
        result.update({"directive": scoped["directive"],
                       "executor": scoped["executor"],
                       "executor_role": scoped["executor_role"],
                       "directive_phase": scoped["directive_phase"],
                       "recipient_role": scoped["recipient_role"],
                       "warnings": scoped["warnings"]})
    return result


def release_decision(
    engine: Engine, decision_id: int, agent_id: str | None = None
) -> dict[str, Any]:
    """Release a HELD decision (plane-only on the MCP side).

    The human's explicit action in the UI. Expiry + re-check before
    execution: an expired decision, a decision for a terminal task, or a
    decision superseded by a newer one for the same task + gate is refused.
    The decision and its linked inbox entry both become RELEASED, so the
    worker can read and ack it (CONSUMED via ack_decision).
    """
    use_actor(agent_id or "human")
    require_role(engine, agent_id, "plane")
    decision = engine.fetchone(
        """SELECT decision_id, task_id, gate, verdict, decided_by, status,
                  expires_at, created_at FROM decisions WHERE decision_id = %s""",
        (decision_id,),
    )
    if decision is None:
        raise ValueError(f"no such decision: {decision_id}")
    with engine.transaction():
        touch_task(engine, decision["task_id"], agent_id or "human")
        return _release_row(engine, decision, agent_id)


def pending_gates(
    engine: Engine,
    task_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """The gates waiting for a human decision: HELD decisions with context.

    The board's pending-gates view (use case 4). Each row carries the
    task, the gate, the verdict filled, who filled it, and when it expires.
    """
    rows = engine.fetchall(
        """SELECT d.decision_id, d.task_id, d.gate, d.verdict, d.decided_by,
                  d.status, d.expires_at, d.created_at, t.status AS task_status,
                  t.phase AS task_phase, t.goal AS task_goal, t.form_id
           FROM decisions d JOIN tasks t ON t.task_id = d.task_id
           WHERE d.status = 'HELD'
           """ + ("AND d.task_id = %s " if task_id is not None else "") + """
           ORDER BY d.created_at ASC
           LIMIT %s""",
        ([task_id] if task_id is not None else []) + [limit or 50],
    )
    return [_serialise(row) for row in rows]
