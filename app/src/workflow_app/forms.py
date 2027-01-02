"""Form validation — checked at migration, when a form is validated.

Design (Layer 1 Q1, user rule 2026-12-07): phases in a form must not
conflict with each other — no two phases may impose contradictory
requirements, and the phase order must respect the pipeline.

The canonical phase order is the 14-step pipeline plus the phases the
extracted forms use, in the order they occur. The snippet-review form's phases
(review-pass-1, adjudication, fix-handling) are not pipeline steps — they are
review-specific phases that occur between charter and done, so they sit in the
same total order. A form's phases must be a subsequence of that order;
test-result-review appears twice in the order (after unit-test and after
manual-test) because it legitimately occurs twice.

L1 conditions (fixed-vocabulary predicates only) may reference a gate verdict
(PASS/FAIL/WAIVE), an artifact's existence, a phase's status, or a human
decision state (HELD/RELEASED). No arithmetic, no free text, no function calls.
This validator checks the shape: every gate a phase names must exist in the
form's gates[], every artifact a phase names must exist in the form's
artifacts[], and every L1 predicate (in a gate's opening condition, where it
is written as a predicate) may only name verdicts / artifacts / phases /
decision states that exist in the form. Free-text conditions are L0 advice
and are not evaluated — they must not be written as predicates.
"""

from __future__ import annotations

import re

# The canonical phase order: the 14-step pipeline (plan -> ... -> DELIVERED)
# plus the intake/charter phases that precede it and the review-specific
# phases the snippet-review form uses, in the order they occur in that form's
# arc (charter -> review-pass-1 -> adjudication -> fix-handling -> done).
# test-result-review appears twice: it legitimately occurs after unit-test and
# again after manual-test.
PIPELINE_SLOTS = [
    "intake",
    "charter",
    "review-pass-1",
    "adjudication",
    "fix-handling",
    "plan",
    "plan-review",
    "human-approval",
    "impl",
    "section-3-1",
    "code-review",
    "fix",
    "unit-test",
    "test-result-review",
    "manual-test",
    "smoke-test",
    "test-result-review",
    "final-review",
    "re-scope",
    "done",
    "delivery-approval",
    "delivered",
]

# The known phases (unique, in canonical order).
PIPELINE_PHASES = list(dict.fromkeys(PIPELINE_SLOTS))

# The fixed L1 vocabulary: gate verdicts, human decision states.
L1_VERDICTS = {"PASS", "FAIL", "WAIVE", "APPROVE", "REJECT", "CAMPAIGN"}
L1_DECISION_STATES = {"HELD", "RELEASED"}

# The statuses a phase may declare (decision #14: each phase carries the
# status the task holds during that phase). CANCEL is not a phase status
# — a task reaches it by human order from PLANNED / IN_PROGRESS / IN_REVIEW,
# not by a phase move.
PHASE_STATUSES = {"PLANNED", "IN_PROGRESS", "IN_REVIEW", "WAITING_FOR_REVIEW", "DONE", "DELIVERED"}

# Canonical FAIL/backward edges (evidence-mandatory re-routing).
# plane.transition enforces this set; assembly and board render it
# filtered to a form's phases. One home — do not mirror it elsewhere.
FAIL_EDGES = frozenset({
    ("plan-review", "plan"), ("human-approval", "plan"),
    ("human-approval", "fix"), ("code-review", "fix"), ("impl", "fix"),
    ("section-3-1", "fix"), ("fix", "code-review"),
    ("fix", "section-3-1"), ("unit-test", "fix"),
    ("test-result-review", "fix"), ("smoke-test", "fix"),
    ("manual-test", "fix"), ("final-review", "fix"),
    ("re-scope", "plan"), ("re-scope", "impl"),
    ("fix-handling", "adjudication"),
})


def form_fail_edges(form: dict) -> list[tuple[str, str]]:
    """FAIL/backward edges applicable to a form: form-declared edges
    when the row carries them, else the canonical set filtered to the
    form's phases, in phase order."""
    names = [str(e.get("phase") or "") for e in (form.get("phases") or [])]
    raw = form.get("fail_edges")
    declared = {(str(p[0]), str(p[1])) for p in raw
                if isinstance(p, (list, tuple)) and len(p) == 2} \
        if isinstance(raw, list) else set()
    edges = {(src, dst) for src, dst in FAIL_EDGES | declared
             if src in names and dst in names}
    order = {name: i for i, name in enumerate(names)}
    return sorted(edges, key=lambda e: (order.get(e[0], 99), order.get(e[1], 99)))

# A predicate looks like "<thing>.<field> = <VALUE>" (e.g. "test_result_review.verdict = PASS").
_PREDICATE_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=\s*([A-Z_]+)\s*$")


class FormValidationError(ValueError):
    """A form fails migration-time validation."""


def validate_phase_order(phases: list[dict]) -> None:
    """Phases must be a subsequence of the canonical slot order.

    Walked with a pointer: each form phase must match the next slot at or
    after the pointer. This handles test-result-review occurring twice (once
    after unit-test, once after manual-test) and rejects out-of-order phases
    and phases repeated more times than the slot list allows.
    """
    pointer = 0
    for entry in phases:
        phase = entry.get("phase")
        if phase not in PIPELINE_PHASES:
            raise FormValidationError(f"unknown phase: {phase!r}")
        try:
            match = PIPELINE_SLOTS.index(phase, pointer)
        except ValueError:
            at = PIPELINE_SLOTS[pointer] if pointer < len(PIPELINE_SLOTS) else "end"
            raise FormValidationError(
                f"phase order violates the pipeline: {phase!r} has no slot "
                f"at or after {at!r}"
            ) from None
        pointer = match + 1


def validate_references(form: dict) -> None:
    """Every gate / artifact a phase names must exist in the form."""
    gate_names = {gate.get("gate") for gate in form.get("gates", [])}
    artifact_names = {art.get("name") for art in form.get("artifacts", [])}
    for entry in form.get("phases", []):
        gate = entry.get("gate")
        if gate is not None and gate not in gate_names:
            raise FormValidationError(
                f"form {form.get('form_id')!r}: phase {entry.get('phase')!r} names unknown gate {gate!r}"
            )
        for artifact in entry.get("artifacts", []):
            if artifact not in artifact_names:
                raise FormValidationError(
                    f"form {form.get('form_id')!r}: phase {entry.get('phase')!r} "
                    f"names unknown artifact {artifact!r}"
                )


def validate_l1_predicates(form: dict) -> None:
    """L1 predicates (where written as predicates) may only use the fixed vocabulary.

    A gate condition written as "<thing>.<field> = <VALUE>" is a predicate and
    is checked: the value must be a known verdict or decision state. Free-text
    conditions are L0 advice and are not checked as predicates.
    """
    for gate in form.get("gates", []):
        condition = gate.get("condition", "")
        match = _PREDICATE_RE.match(condition)
        if match is None:
            continue  # free text: L0 advice, not a predicate
        value = match.group(2)
        if value not in L1_VERDICTS and value not in L1_DECISION_STATES:
            raise FormValidationError(
                f"form {form.get('form_id')!r}: gate {gate.get('gate')!r} predicate "
                f"uses unknown value {value!r}"
            )


def validate_phase_statuses(form: dict) -> None:
    """Every phase carries a declared status (decision #14).

    The status is the status the task holds during that phase, from the
    known set. A phase without a status, or with an unknown one, fails
    migration-time validation.
    """
    for entry in form.get("phases", []):
        status = entry.get("status")
        if status not in PHASE_STATUSES:
            raise FormValidationError(
                f"form {form.get('form_id')!r}: phase {entry.get('phase')!r} "
                f"has no declared status (expected one of "
                f"{', '.join(sorted(PHASE_STATUSES))})"
            )


def validate_status_path(engine, form: dict) -> None:
    """The status sequence implied by the phase moves must be a legal path
    through the transition table (decision #14).

    Consecutive distinct statuses in the form's phase order must each be a
    row in the transition table — the global rows (form_id NULL) or rows
    for this form. Needs the DB (the table); called after the forms and the
    transitions are loaded, not from validate_form.
    """
    statuses: list[str] = []
    for entry in form.get("phases", []):
        status = entry.get("status")
        if not statuses or statuses[-1] != status:
            statuses.append(status)
    rows = engine.fetchall(
        """SELECT from_status, to_status FROM transitions
           WHERE form_id IS NULL OR (form_id = %s AND form_version = %s)""",
        (form.get("form_id"), form.get("form_version", 0)),
    )
    legal = {(row["from_status"], row["to_status"]) for row in rows}
    for before, after in zip(statuses, statuses[1:]):
        if (before, after) not in legal:
            raise FormValidationError(
                f"form {form.get('form_id')!r}: status sequence {before} -> "
                f"{after} is not a legal transition-table path"
            )


def validate_slot_policy(form: dict) -> None:
    """The decisiveness slot policy (v7.0.5 form v1): per slot type Q/D/F,
    whether agents resolve first, which attempt roles are required, whether
    evidence is required, and which triggers force human fill. Absent
    (form v0) is valid — no policy, grandfathered."""
    policy = form.get("slot_policy")
    if policy is None:
        return
    if not isinstance(policy, dict):
        raise FormValidationError("slot_policy must be an object keyed by slot type")
    for slot_type, entry in policy.items():
        if slot_type not in ("Q", "D", "F"):
            raise FormValidationError(f"slot_policy: unknown slot type {slot_type!r}")
        if not isinstance(entry, dict):
            raise FormValidationError(f"slot_policy[{slot_type}] must be an object")
        for role in entry.get("attempts_required") or []:
            if role not in ("worker", "plane"):
                raise FormValidationError(
                    f"slot_policy[{slot_type}].attempts_required: {role!r} "
                    "is not a role that attempts (worker/plane)"
                )


def validate_form(form: dict) -> None:
    """Run all migration-time checks for one form row."""
    if not form.get("form_id"):
        raise FormValidationError("form has no form_id")
    if not form.get("phases"):
        raise FormValidationError(f"form {form.get('form_id')!r} has no phases")
    if not form.get("done_criteria"):
        raise FormValidationError(f"form {form.get('form_id')!r} has no done_criteria")
    validate_slot_policy(form)
    validate_step_schema(form)
    validate_phase_order(form["phases"])
    validate_phase_statuses(form)
    validate_references(form)
    validate_l1_predicates(form)


ACTORS = {"worker", "plane", "human", "review-subagent", "plane+human"}

def validate_step_schema(form):
    """Form v2 typed step schema: step_id/actor/task/constraints/output/
    evidence + skill pointers + free-text escape. Absent = grandfathered."""
    seen=set()
    for e in form.get("phases",[]):
        if "step_id" not in e and "actor" not in e: continue
        sid=e.get("step_id")
        if not sid or sid in seen: raise FormValidationError(f"step_id missing/duplicate: {sid!r}")
        seen.add(sid)
        if e.get("actor") not in ACTORS: raise FormValidationError(f"step {sid}: unknown actor {e.get('actor')!r}")
        for k in ("task","constraints","output","evidence"):
            if k not in e: raise FormValidationError(f"step {sid}: missing typed field {k}")
        for ptr in e.get("skill_pointers",[]):
            if not str(ptr).startswith("skill:"): raise FormValidationError(f"step {sid}: bad skill pointer {ptr!r}")
        for var in e.get("variables",[]):
            if not var.get("name") or var.get("type") not in ("string","number","boolean","enum"):
                raise FormValidationError(f"step {sid}: bad typed variable {var!r}")

def render_step_instruction(entry, bindings=None):
    """Golden-render a typed step; ${var} / ${var:default} binding."""
    bindings=bindings or {}
    def sub(text):
        def rep(m):
            name,default=m.group(1),m.group(2)
            if name in bindings: return str(bindings[name])
            if default is not None: return default
            raise FormValidationError(f"missing required variable {name}")
        return re.sub(r"\$\{([A-Za-z0-9_]+)(?::([^}]*))?\}",rep,str(text))
    lines=[f"STEP {entry.get('step_id')} {entry.get('phase')} actor={entry.get('actor')}",
           f"TASK: {sub(entry.get('task',''))}",f"CONSTRAINTS: {sub(entry.get('constraints',''))}",
           f"OUTPUT: {sub(entry.get('output',''))}",f"EVIDENCE: {sub(entry.get('evidence',''))}"]
    if entry.get("skill_pointers"): lines.append("SKILLS: "+", ".join(entry["skill_pointers"]))
    if entry.get("free_text"): lines.append(f"NOTE: {sub(entry['free_text'])}")
    return "\n".join(lines)
