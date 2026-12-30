"""The scenario suite (eval) — Layer 1 Q1.

The scenario suite is the pre-live form validation: synthetic tasks driven
through the transition tool before any live task runs — legal transitions
allowed, illegal refused — like v6's eval. The scenarios are data in the
``scenarios`` table (seeded from ``seeds/scenarios.json``, migration 0008),
and the suite is run by ``workflow-app eval`` and by ``update`` after
seeding.

Each scenario creates a synthetic task (slug ``eval-<scenario_id>``) under
its form, attempts its moves in order through the app's own ``transition``
(plane.transition, the production path — not a reimplementation), and checks
the outcome against the move's ``expect``. A move's ``setup`` says what the
runner satisfies on the LEAVING phase first: "full" (gate + required
artifacts), "none", "gate-only", "artifacts-only", "fail-review" (a recorded
FAIL verdict for the leaving gate). The setup uses the
production paths where they exist (fill_decision + release_decision for
human gates) and direct inserts where the gate check reads a table
(reviews, close-evidence artifacts) — the setup is the harness arranging
state, the transition under test is the production code.

After a scenario the synthetic task and its rows are deleted (the cleanup
pattern from the full-run test); the audit rows remain — append-only, the
record that the eval ran. The suite never touches a live task: every
synthetic task carries the ``eval-`` slug prefix.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from workflow_app.db import Engine, now_epoch, parse_json, parse_json_fields, use_actor
from workflow_app.human import fill_decision, release_decision
from workflow_app.plane import CLOSE_EVIDENCE_ARTIFACT, transition
from workflow_app.roles import declare_role

EVAL_PROJECT_ID = "eval"
EVAL_PROJECT_NAME = "eval (scenario suite)"
EVAL_TASK_PREFIX = "eval-"

# Verdicts that refuse a gate (a human decision with one of these does not
# satisfy it). The setup picks the first declared verdict that is not one.
REFUSAL_VERDICTS = {"REJECT", "FAIL"}

_CLEANUP_TABLES = (
    "claims", "notices", "inbox", "qa", "reviews", "worklog",
    "artifacts", "decisions", "metrics",
)

# A minimal valid close evidence (the shape evidence.verify_close_evidence
# accepts): the gate command exited 0 with verbatim output, the diff lists
# the files (none here — the evidence is the harness arranging state, not a
# real gate run), no excerpts.
_MINIMAL_EVIDENCE = {
    "gate_command": {"command": "eval", "exit_code": 0, "output": "eval: ok\n"},
    "diff": {"files": []},
    "excerpts": [],
}


def load_scenarios(engine: Engine) -> list[dict[str, Any]]:
    """All scenarios, ordered by scenario_id."""
    rows = engine.fetchall(
        "SELECT scenario_id, form_id, form_version, description, moves "
        "FROM scenarios ORDER BY scenario_id"
    )
    # moves is stored as TEXT JSON (design §3.1): parse it at the fetch site.
    out = []
    for row in rows:
        moves = parse_json(row.get("moves")) or []
        # Compact form: {"start": {phase,status}, "moves": [...]} — the
        # scenario starts at a state another scenario's full arc already
        # covers, instead of replaying that arc (eval trim 2026-12-29).
        if isinstance(moves, dict):
            out.append({**row, "start": moves.get("start"),
                        "moves": moves.get("moves") or []})
        else:
            out.append({**row, "moves": moves})
    return out


def seed_scenarios(engine: Engine, seeds_dir: Path) -> int:
    """Load seeds/scenarios.json (idempotent). Returns the rows attempted."""
    use_actor("system")
    data = json.loads((seeds_dir / "scenarios.json").read_text(encoding="utf-8"))
    count = 0
    for scenario in data["scenarios"]:
        engine.execute(
            """INSERT INTO scenarios (scenario_id, form_id, form_version, description, moves, created_at)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (scenario_id) DO UPDATE SET
                   form_id = EXCLUDED.form_id,
                   form_version = EXCLUDED.form_version,
                   description = EXCLUDED.description,
                   moves = EXCLUDED.moves""",
            (
                scenario["scenario_id"],
                scenario["form_id"],
                scenario.get("form_version"),
                scenario["description"],
                json.dumps({"start": scenario["start"], "moves": scenario["moves"]}
                           if scenario.get("start") else scenario["moves"]),
                now_epoch(),
            ),
        )
        count += 1
    return count


def _ensure_eval_project(engine: Engine) -> None:
    engine.execute(
        "INSERT INTO projects (project_id, name, created_at) VALUES (%s, %s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (EVAL_PROJECT_ID, EVAL_PROJECT_NAME, now_epoch()),
    )


def _ensure_plane_agent(engine: Engine) -> str:
    """A plane agent for the runner (the production path needs a plane role).

    The plane claims the eval project (design §2.5, item 4) — the project
    row must exist before the claim, so ensure it first.
    """
    _ensure_eval_project(engine)
    row = declare_role(engine, "plane", pid=os.getpid(), harness="eval",
                       project_id=EVAL_PROJECT_ID)
    return row["agent_id"]


def _cleanup_task(engine: Engine, task_id: str) -> None:
    for table in _CLEANUP_TABLES:
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _gate_for_phase(form: dict[str, Any], phase: str) -> dict[str, Any] | None:
    entry = next(
        (item for item in form.get("phases") or [] if item.get("phase") == phase),
        None,
    )
    if entry is None or not entry.get("gate"):
        return None
    return next(
        (item for item in form.get("gates") or [] if item.get("gate") == entry["gate"]),
        None,
    )


def _satisfy_gate(engine: Engine, task_id: str, form: dict[str, Any], phase: str) -> None:
    """Satisfy the leaving phase's gate, if it needs a record (idempotent)."""
    gate = _gate_for_phase(form, phase)
    if gate is None:
        return
    gate_name = gate["gate"]
    gate_type = gate.get("type")
    verdicts = gate.get("verdicts") or []
    if gate_type == "human decision":
        row = engine.fetchone(
            """SELECT 1 AS ok FROM decisions WHERE task_id = %s AND gate = %s
               AND verdict NOT IN ('REJECT', 'FAIL')
               AND status IN ('RELEASED', 'CONSUMED')""",
            (task_id, gate_name),
        )
        if row is not None:
            return
        verdict = next((v for v in verdicts if v not in REFUSAL_VERDICTS), None)
        if verdict is None:
            raise ValueError(f"gate {gate_name!r} has no non-refusal verdict to satisfy it with")
        filled = fill_decision(engine, task_id, gate_name, verdict, decided_by="eval")
        release_decision(engine, filled["decision_id"])
    elif gate_type == "plane check" and "PASS" in verdicts and "FAIL" in verdicts:
        row = engine.fetchone(
            """SELECT 1 AS ok FROM reviews WHERE task_id = %s
               AND (phase = %s OR phase = %s) AND verdict = 'PASS'""",
            (task_id, phase, gate_name),
        )
        if row is None:
            engine.execute(
                """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings, created_at)
                   VALUES (%s, %s, 'eval', 'PASS', '[]', %s)""",
                (task_id, phase, now_epoch()),
            )
    elif gate_type == "tool check":
        row = engine.fetchone(
            """SELECT 1 AS ok FROM artifacts WHERE task_id = %s
               AND name = %s AND phase = %s""",
            (task_id, CLOSE_EVIDENCE_ARTIFACT, phase),
        )
        if row is None:
            engine.execute(
                """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref, created_at)
                   VALUES (%s, %s, %s, 'document', false, %s, %s)""",
                (task_id, CLOSE_EVIDENCE_ARTIFACT, phase, json.dumps(_MINIMAL_EVIDENCE), now_epoch()),
            )
    # fix-routing ("routed") and anything else: no recorded check exists —
    # the artifacts check is the gate. Nothing to satisfy.


def _satisfy_artifacts(engine: Engine, task_id: str, form: dict[str, Any], phase: str) -> None:
    """Satisfy the leaving phase's required artifacts (idempotent)."""
    by_name = {art.get("name"): art for art in form.get("artifacts") or []}
    entry = next(
        (item for item in form.get("phases") or [] if item.get("phase") == phase),
        None,
    )
    if entry is None:
        return
    from workflow_app.closeproof import close_doc_set, SMOKE_PHASES
    if phase in SMOKE_PHASES:
        # The close doc set is charter-count driven and NOT declared
        # required in the forms row (required_when rides the CAMPAIGN
        # decision) — seed it independently of the required filter below.
        for doc_name in close_doc_set(engine, task_id, form, phase)["names"]:
            doc_row = engine.fetchone(
                "SELECT 1 AS ok FROM artifacts WHERE task_id = %s AND name = %s",
                (task_id, doc_name),
            )
            if doc_row is None:
                engine.execute(
                    """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref, created_at)
                       VALUES (%s, %s, %s, 'document', true, %s, %s)""",
                    (task_id, doc_name, phase, f"/eval/{doc_name}", now_epoch()),
                )
    for name in entry.get("artifacts") or []:
        art = by_name.get(name)
        if art is None or not art.get("required"):
            continue
        if art.get("kind") == "row":
            if name == "qa.md":
                row = engine.fetchone("SELECT 1 AS ok FROM qa WHERE task_id = %s", (task_id,))
                if row is None:
                    engine.execute(
                        """INSERT INTO qa (task_id, question, answer, status, created_at)
                           VALUES (%s, 'eval', 'eval', 'ANSWERED', %s)""",
                        (task_id, now_epoch()),
                    )
            elif name == "review.md":
                row = engine.fetchone(
                    "SELECT 1 AS ok FROM reviews WHERE task_id = %s", (task_id,)
                )
                if row is None:
                    engine.execute(
                        """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings, created_at)
                           VALUES (%s, %s, 'eval', 'PASS', '[]', %s)""",
                        (task_id, phase, now_epoch()),
                    )
            elif name == "manual-testing.md":
                # Must mirror the closeproof semantics: the
                # row is satisfied by a WAIVE on the question gate OR a
                # test-result-review verdict stamped with THIS phase —
                # the bare-existence probe could not tell the unit-test
                # close PASS (an earlier phase entry) from the smoke-test
                # close verdict.
                from workflow_app.closeproof import close_row_satisfied
                row = (
                    {"ok": 1}
                    if close_row_satisfied(engine, task_id, phase, name, "decisions")
                    else None
                )
                if row is None:
                    # A direct insert, not fill_decision: the manual-testing
                    # record is a verdict table / WAIVER the artifact check
                    # reads, and fill_decision would refuse the gate on
                    # forms that do not declare it (snippet-review, where
                    # manual-test is WAIVED at charter by design). Stamped
                    # with the closing phase so close_row_satisfied sees it.
                    engine.execute(
                        """INSERT INTO decisions (task_id, gate, verdict, decided_by, status, phase, created_at)
                           VALUES (%s, 'test-result-review', 'PASS', 'eval', 'RELEASED', %s, %s)""",
                        (task_id, phase, now_epoch()),
                    )
        else:
            row = engine.fetchone(
                "SELECT 1 AS ok FROM artifacts WHERE task_id = %s AND name = %s",
                (task_id, name),
            )
            if row is None:
                ref = '["eval123"]' if name.endswith("-commits") else f"/eval/{name}"
                engine.execute(
                    """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref, created_at)
                       VALUES (%s, %s, %s, 'document', true, %s, %s)""",
                    (task_id, name, phase, ref, now_epoch()),
                )


def _satisfy_phase(engine: Engine, task_id: str, form: dict[str, Any], phase: str, mode: str) -> None:
    """Satisfy the leaving phase per the move's setup mode."""
    if mode == "fail-review":
        # Record a FAIL verdict for the leaving phase's gate (the
        # impl -> fix route: review requested while pointer is impl).
        gate = _gate_for_phase(form, phase)
        gate_name = gate["gate"] if gate else phase
        engine.execute(
            """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings, created_at)
               VALUES (%s, %s, 'eval', 'FAIL', '[]', %s)""",
            (task_id, gate_name, now_epoch()),
        )
    if mode in ("full", "gate-only"):
        _satisfy_gate(engine, task_id, form, phase)
    if mode in ("full", "artifacts-only"):
        _satisfy_artifacts(engine, task_id, form, phase)


def _form_for_task(engine: Engine, task: dict[str, Any]) -> dict[str, Any]:
    row = engine.fetchone(
        "SELECT phases, gates, artifacts FROM forms "
        "WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if row is None:
        raise ValueError(f"no form row for task {task['task_id']!r}")
    # The form's JSON columns are stored as TEXT (design §3.1): parse them
    # back into lists at the fetch site.
    return parse_json_fields(dict(row), "phases", "gates", "artifacts")


def run_scenario(engine: Engine, scenario: dict[str, Any], plane_agent: str) -> dict[str, Any]:
    """Run one scenario. Returns {scenario_id, form_id, passed, moves_checked, failures}."""
    from workflow_app.plane import create_task

    scenario_id = scenario["scenario_id"]
    task_id = f"{EVAL_TASK_PREFIX}{scenario_id}"
    failures: list[str] = []
    moves_checked = 0
    try:
        _ensure_eval_project(engine)
        task = create_task(
            engine, scenario["form_id"], f"eval: {scenario['description']}",
            EVAL_PROJECT_ID, task_id=task_id, agent_id=plane_agent,
        )
        form = _form_for_task(engine, task)
        if scenario.get("start"):
            # Harness arranging state (like the direct inserts in setup):
            # place the synthetic task at the covered arc's end state.
            engine.execute(
                "UPDATE tasks SET phase = %s, status = %s WHERE task_id = %s",
                (scenario["start"]["phase"], scenario["start"]["status"], task_id),
            )
        for move in scenario["moves"]:
            moves_checked += 1
            target_phase = move.get("phase")
            to_status = move.get("to_status")
            evidence = move.get("evidence")
            expect = move.get("expect")
            note = move.get("note") or f"move {moves_checked}"
            current = engine.fetchone(
                "SELECT status, phase FROM tasks WHERE task_id = %s", (task_id,)
            )
            _satisfy_phase(engine, task_id, form, current["phase"], move.get("setup", "none"))
            try:
                result = transition(
                    engine, task_id, phase=target_phase, evidence=evidence,
                    to_status=to_status, agent_id=plane_agent, human_order=bool(move.get("human_order")),
                )
            except ValueError as exc:
                if expect == "refused":
                    continue
                failures.append(f"move {moves_checked} ({note}): expected allowed, refused: {exc}")
                break
            if expect == "refused":
                failures.append(
                    f"move {moves_checked} ({note}): expected refused, allowed "
                    f"(phase {result['phase']!r}, status {result['status']!r})"
                )
                break
            if target_phase is not None and result["phase"] != target_phase:
                failures.append(
                    f"move {moves_checked} ({note}): landed at phase "
                    f"{result['phase']!r}, expected {target_phase!r}"
                )
                break
            if to_status is not None and result["status"] != to_status:
                failures.append(
                    f"move {moves_checked} ({note}): landed at status "
                    f"{result['status']!r}, expected {to_status!r}"
                )
                break
    except Exception as exc:  # noqa: BLE001 — a scenario failure is a result, not a crash
        failures.append(f"scenario error: {exc}")
    finally:
        _cleanup_task(engine, task_id)
    return {
        "scenario_id": scenario_id,
        "form_id": scenario["form_id"],
        "passed": not failures,
        "moves_checked": moves_checked,
        "failures": failures,
    }


def run_eval(engine: Engine) -> dict[str, Any]:
    """Run the whole scenario suite. Returns the summary (and audits it)."""
    use_actor("system")
    from workflow_app.audit import record_audit

    scenarios = load_scenarios(engine)
    if not scenarios:
        return {
            "scenarios": 0, "passed": 0, "failed": 0, "moves_checked": 0,
            "failures": ["no scenarios seeded — run `workflow-app update` first"],
        }
    plane_agent = _ensure_plane_agent(engine)
    results = [run_scenario(engine, scenario, plane_agent) for scenario in scenarios]
    passed = sum(1 for r in results if r["passed"])
    failures = [f"{r['scenario_id']}: {f}" for r in results for f in r["failures"]]
    summary = {
        "scenarios": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "moves_checked": sum(r["moves_checked"] for r in results),
        "failures": failures,
        "results": results,
    }
    record_audit(engine, "eval", "scenario-suite", "eval:run", "eval")
    return summary
