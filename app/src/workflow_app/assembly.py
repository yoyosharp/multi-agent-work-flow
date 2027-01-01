"""Assembled-instruction composer — template filled with DB data.

Design (§2.4, sample v7-sample-assembled-instruction.md):
    assembled instruction = role template
                          + task's form (form + recorded version)
                          + transition table (the pipeline order)
                          + config (global, then project-level overrides)
                          + task state (status, phase, claim, gate verdicts)

The agent reads the assembled instruction once, at boot, then calls
declare_role and reads state after that through the compact tools — it does
not re-read the instruction to learn the state. If the task's form version
changes (migration) after grant, the instruction does not change: the task
keeps its recorded form/version.

The plane has no single task, so its assembly is the template + the
transition table + the config (global only — no project scope), with the task
state read via the tools after declare_role. Project guidance
(``project_notes``) rides task assembly as a prominent section; in
role-only assembly it is delivered by declare_role's boot_state once
the project is declared.
"""

from __future__ import annotations

from typing import Any

from workflow_app.db import Engine, parse_json, parse_json_fields
from workflow_app.project_notes import (
    PROJECT_NOTES_KEY,
    normalize_project_notes,
)
from workflow_app.tools import _serialise

# What each role may call (design §4). The tools themselves land phase by
# phase; the instruction lists the role's set, as the design states it.
ROLE_TOOLS: dict[str, list[str]] = {
    "plane": [
        "create_task(form, goal, ...)",
        "transition(task, phase, evidence)",
        "update_task",
        "submit_artifact(task, name, content) — plane-actor phases only (intake/charter)",
        "ask_qa(task, question) — plane-actor phases only (requirement gathering)",
        "spawn(worker, task, phase)",
        "ratify(claim)",
        "release_claim(claim_id, resource_tokens?)",
        "fill_decision(task, gate, verdict)",
        "release_decision(decision_id)",
        "pending_area(action, ...)",
        "closecheck(task)",
        "request_review(task, phase)",
        "record_review(review_id, verdict, findings) — plane-called after your review-subagent reports; findings author Fn slots",
        "prepare_delivery(task-set)",
        "load_config(source)",
        "ack_decision(inbox entry addressed to the plane)",
        "ack_notice(notice addressed to the plane; bulk by notice_type/before)",
        "resolve_slot(task, Q/D/F, ref, outcome) — decisiveness attempts/resolutions/escalations",
        "node_pause(paused) — pause/resume this node cleanly (update / shutdown)",
        "heartbeat(held, eta_seconds, awaiting) — held report; ETA wake point for parallel waits",
    ],
    "worker": [
        "claim(task, phase, worker)",
        "submit_artifact(task, name, content)",
        "log_work",
        "send_inbox",
        "ask_qa",
        "heartbeat(held, eta_seconds, awaiting) — node_paused in response; ETA wake point",
        "liveness",
        "ack_decision(decision)",
        "ack_notice(notice addressed to the worker; bulk by notice_type/before)",
        "resolve_slot(task, Q/D/F, ref, outcome) — decisiveness attempts/resolutions/escalations",
    ],
    "helper": [
        "install",
        "init",
        "update",
        "migrate",
        "guard_check(action, role)",
    ],
    "scoper": [
        "— no workflow tools; the scoper reads state and talks to the user —",
    ],
}

# Canonical tool NAMES per role (context-tax filter, 2026-12-29): the
# MCP server registers only these when started for a known role
# (`workflow-app mcp --role worker` / WORKFLOW_MCP_ROLE), so a session
# does not pay schema chars for tools its role can never call. The
# unfiltered server (daemon HTTP, plain `mcp`) still serves all 37 —
# role is unknown at connect time there. Keep in sync with ROLE_TOOLS
# prose above; union over roles must stay the full tool set (test).
READ_TOOL_NAMES = frozenset({
    "health_check", "status", "metrics", "list_tasks", "get_task",
    "get_artifact", "get_notices", "get_inbox", "list_forms",
    "get_form", "declare_role", "register_agent",
})
ROLE_TOOL_NAMES: dict[str, frozenset[str]] = {
    "plane": READ_TOOL_NAMES | frozenset({
        "create_task", "transition", "update_task", "submit_artifact",
        "ask_qa", "spawn", "ratify", "release_claim", "fill_decision",
        "release_decision", "pending_area", "closecheck",
        "request_review", "record_review", "prepare_delivery",
        "load_config", "ack_decision", "ack_notice", "resolve_slot",
        "node_pause", "heartbeat",
    }),
    "worker": READ_TOOL_NAMES | frozenset({
        "claim", "submit_artifact", "log_work", "send_inbox", "ask_qa",
        "heartbeat", "liveness", "ack_decision", "ack_notice",
        "resolve_slot",
    }),
    # Helper diagnoses, never drives tasks: reads + liveness signals.
    "helper": READ_TOOL_NAMES | frozenset({"heartbeat", "liveness"}),
    # Scoper reads state and talks to the user (ROLE_TOOLS prose).
    "scoper": READ_TOOL_NAMES,
}

READ_TOOLS = [
    "health_check",
    "status(agent_id?)",
    "metrics(agent_id?)",
    "list_tasks(filter) / get_task(task)",
    "get_artifact(task, name)",
    "get_notices",
    "get_inbox",
    "list_forms / get_form",
    "declare_role(role, task)",
    "register_agent(pid, harness, role, task, node)",
]

MUST_NOT = [
    "No decide_transition (the plane decides; the tool executes).",
    "No override_gate or skip_gate.",
    "No edit_state_direct (no raw DB writes past the tools).",
    "No worker-side grant.",
    "No delete_task without human approval.",
    "Domain guard: no secrets / settings / hooks writes; no rm -rf, force-push, "
    "or curl except localhost; no raw kill.",
    "If the app is down: all nodes go stale. Do not act on cached state — no "
    "claiming, no transitions on stale reads. Discovery reads (codebase, "
    "evidence, requirements) are fine; workflow reads (tasks, claims, notices, "
    "inbox, qa, review, gates) are blocked. Go idle and tell the human.",
]


def _template(engine: Engine, role: str) -> str:
    row = engine.fetchone("SELECT template FROM agent_roles WHERE name = %s", (role,))
    if row is None:
        raise ValueError(f"no such role: {role!r}")
    return row["template"]


def _transition_order(engine: Engine) -> list[dict[str, Any]]:
    """The global pipeline order (form_id NULL rows), in table order."""
    rows = engine.fetchall(
        """SELECT from_status, to_status, gate FROM transitions
           WHERE form_id IS NULL ORDER BY transition_id"""
    )
    return [_serialise(row) for row in rows]


def _effective_config(engine: Engine, project_id: str | None) -> list[dict[str, Any]]:
    """Global config, then project-level overrides (same key: project wins)."""
    rows = engine.fetchall(
        """SELECT config_key, scope, project_id, config_value FROM config
           WHERE scope = 'global' OR project_id = %s
           ORDER BY config_key, scope""",
        (project_id,),
    )
    effective: dict[str, dict[str, Any]] = {}
    for row in rows:
        # Global rows sort before project rows for the same key, so the
        # project row overwrites the global one. config_value is stored
        # as TEXT JSON (design §3.1): parse it back at the fetch site.
        value = parse_json(row.get("config_value"))
        if row["config_key"] == PROJECT_NOTES_KEY:
            # Standing guidance is project scope only: a global row is
            # never any project's notes. Canonical list shape (a legacy
            # string row reads as one note); malformed reads as none.
            if row["scope"] != "project":
                continue
            try:
                value = normalize_project_notes(value)
            except ValueError:
                value = []
        effective[row["config_key"]] = _serialise({
            **row, "config_value": value,
        })
    return [effective[key] for key in sorted(effective)]


def _format_transition_order(order: list[dict[str, Any]]) -> str:
    lines = []
    for row in order:
        gate = f" (gate: {row['gate']})" if row.get("gate") else ""
        lines.append(f"- {row['from_status']} → {row['to_status']}{gate}")
    return "\n".join(lines)


def _format_config(config: list[dict[str, Any]]) -> str:
    lines = []
    for row in config:
        if row["config_key"] == PROJECT_NOTES_KEY:
            # Rendered as the prominent project-guidance section, not
            # buried as a generic config row.
            continue
        scope = f"{row['scope']}" + (f" / {row['project_id']}" if row.get("project_id") else "")
        lines.append(f"- {row['config_key']} [{scope}]: {row['config_value']}")
    return "\n".join(lines) if lines else "- (no config rows)"


def _format_project_notes(notes: list[str]) -> str:
    return "\n".join(f"- {note}" for note in notes)


def _format_form(form: dict[str, Any]) -> str:
    phases = [entry.get("phase") for entry in (form.get("phases") or [])]
    gates = [
        f"{gate.get('gate')} ({gate.get('type')}; verdicts: {', '.join(gate.get('verdicts') or [])})"
        for gate in (form.get("gates") or [])
    ]
    artifacts = [
        f"{art.get('name')} ({art.get('kind')}, phase {art.get('phase')}"
        + (", required" if art.get("required") else ", optional")
        + ")"
        for art in (form.get("artifacts") or [])
    ]
    return "\n".join(
        [
            f"**Form:** {form['form_id']} (version {form['form_version']}; "
            "no version currently — versioning starts on the first change via migration)"
            if form["form_version"] == 0
            else f"**Form:** {form['form_id']} (version {form['form_version']})",
            "",
            "**Charter requirements:**",
            *[f"- {req}" for req in (form.get("charter_requirements") or [])],
            "",
            f"**Phases:** {' → '.join(phases)}",
            "",
            "**Gates:**",
            *[f"- {gate}" for gate in gates],
            "",
            "**Artifacts:**",
            *[f"- {art}" for art in artifacts],
            "",
            "**DONE requires:** " + str((form.get("done_criteria") or {}).get("done", "")),
            "**DELIVERED requires:** " + str((form.get("done_criteria") or {}).get("delivered", "")),
            "",
            "**Carve-outs:**",
            *[f"- {c}" for c in (form.get("carve_outs") or [])],
            *_format_slot_policy(form),
        ]
    )


def _format_slot_policy(form: dict[str, Any]) -> list[str]:
    """The decisiveness slot policy lines (form v1+; absent on v0)."""
    policy = form.get("slot_policy") or {}
    if not policy:
        return []
    lines = ["", "**Slot policy (decisiveness):** resolve what you can; "
             "only the residue prompts the human. Record attempts and "
             "self-resolutions with resolve_slot."]
    for slot_type in ("Q", "D", "F"):
        entry = policy.get(slot_type) or {}
        if entry.get("rule"):
            lines.append(f"- {slot_type}n: {entry['rule']}")
    return lines


def compose_assembled_instruction(
    engine: Engine, role: str, task_id: str | None = None,
    agent_id: str | None = None
) -> str:
    """Compose the assembled instruction for a role, optionally for a task."""
    template = _template(engine, role)
    order = _transition_order(engine)
    parts = [f"# Assembled instruction — {role}", ""]
    if task_id is not None:
        task = engine.fetchone(
            """SELECT task_id, project_id, form_id, form_version, status, phase, goal
               FROM tasks WHERE task_id = %s""",
            (task_id,),
        )
        if task is None:
            raise ValueError(f"no such task: {task_id!r}")
        from workflow_app.roles import caller_project_id
        declared = caller_project_id(engine, agent_id)
        if declared and task.get("project_id") != declared:
            raise ValueError(
                f"cross-project read refused: task {task_id!r} is in project "
                f"{task.get('project_id')!r}, caller declared {declared!r} — "
                "assembled_for_task is project-scoped; helper exempt, "
                "undeclared caller unscoped")
        parts += [f"**Task:** {task['task_id']}", f"**Project:** {task['project_id']}", ""]
        config = _effective_config(engine, task["project_id"])
    else:
        # Role-only assembly has no project context: no specific
        # project's notes can ride here — declare_role boot_state is
        # the delivery path once the project is declared.
        config = _effective_config(engine, None)
    parts += ["## 1. Your role — " + role, "", template, ""]
    if task_id is not None:
        notes = next(
            (row["config_value"] for row in config
             if row["config_key"] == PROJECT_NOTES_KEY),
            [],
        )
        if notes:
            parts += [
                "## Project guidance (project_notes)",
                "",
                "Standing guidance for every agent in this project, "
                "recorded by the plane/human — follow it:",
                "",
                _format_project_notes(notes),
                "",
            ]
    if task_id is not None:
        form = engine.fetchone(
            """SELECT form_id, form_version, schema_version, phases, gates, artifacts,
                      charter_requirements, done_criteria, carve_outs, slot_policy
               FROM forms WHERE form_id = %s AND form_version = %s""",
            (task["form_id"], task["form_version"]),
        )
        # The form's JSON columns are stored as TEXT (design §3.1): parse
        # them back before formatting.
        form = parse_json_fields(
            form, "phases", "gates", "artifacts", "charter_requirements",
            "done_criteria", "carve_outs", "slot_policy",
        )
        parts += ["## 2. Your task and form", "", _format_form(form), ""]
        claim = engine.fetchone(
            """SELECT worker_id, phase, resource_tokens, status, reason
               FROM claims WHERE task_id = %s ORDER BY claim_id DESC LIMIT 1""",
            (task_id,),
        )
        decisions = engine.fetchall(
            "SELECT gate, verdict, decided_by FROM decisions WHERE task_id = %s ORDER BY decision_id",
            (task_id,),
        )
        open_qa = engine.fetchone(
            "SELECT count(*) AS n FROM qa WHERE task_id = %s AND status = 'OPEN'", (task_id,)
        )
        reviews = engine.fetchall(
            "SELECT phase, reviewer, verdict FROM reviews WHERE task_id = %s ORDER BY review_id",
            (task_id,),
        )
        next_steps = [row for row in order if row["from_status"] == task["status"]]
        state_lines = [
            f"- **Status:** {task['status']}. **Phase:** {task['phase']}.",
            f"- **Goal:** {task['goal'] or '(none recorded)'}",
            "- **Claim:** "
            + (
                f"{claim['status']} to {claim['worker_id']}, phase {claim['phase']}"
                if claim is not None
                else "none"
            ),
            "- **Next step:** "
            + (
                "; ".join(
                    f"{row['to_status']}" + (f" (gate: {row['gate']})" if row.get("gate") else "")
                    for row in next_steps
                )
                if next_steps
                else "(terminal — no transition out of this status)"
            ),
            "- **Gate verdicts so far:** "
            + (
                "; ".join(f"{d['gate']} = {d['verdict']} (by {d['decided_by']})" for d in decisions)
                if decisions
                else "none recorded"
            ),
            f"- **Open questions (qa):** {open_qa['n']}.",
            "- **Review verdicts:** "
            + (
                "; ".join(f"{r['phase']}: {r['verdict']} (by {r['reviewer']})" for r in reviews)
                if reviews
                else "none recorded"
            ),
        ]
        parts += ["## 3. Where the task is right now", "", *state_lines, ""]
    parts += [
        "## 4. Transition table (the pipeline order)",
        "",
        _format_transition_order(order),
        "",
        "## 5. Config (global, then project-level overrides)",
        "",
        _format_config(config),
        "",
        "## 6. What you may call",
        "",
        *[f"- `{tool}`" for tool in ROLE_TOOLS.get(role, [])],
        "",
        "**Read tools (every agent):**",
        *[f"- `{tool}`" for tool in READ_TOOLS],
        "",
        "## 7. What you must not do",
        "",
        *[f"- {line}" for line in MUST_NOT],
        "",
    ]
    return "\n".join(parts)
