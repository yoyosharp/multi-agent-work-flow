"""The app-generated control-plane summary (design §5.4, Layer 5 Q4).

The app composes the control-plane summary from the DB — each task's
purpose, status, acceptance outcome, key blocker / risk, next action, and
report link; at IN_REVIEW, the worker's method + case-derivation trace
alongside the diff summary. The app can't judge; the human judges from
the summary; if the human can't judge, he tells the plane to do it. The
plane's judgment instruction stays as it is.

This enforces report-first by construction: the app can only compose from
the reports (worklog, reviews, decisions, artifacts) — it never invents
a judgment. A summary entry with nothing to report says so plainly.
"""

from __future__ import annotations

import html
import json
from typing import Any

from workflow_app.db import Engine, epoch_to_iso, parse_json, parse_json_fields


def _phase_names(form: dict[str, Any]) -> list[str]:
    return [entry.get("phase") for entry in form.get("phases") or []]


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


def _blocker(engine: Engine, task_id: str) -> dict[str, Any] | None:
    """The task's key blocker / risk, if any — the most recent blocking item.

    Order: an OPEN question, a FAIL review, a HELD decision awaiting the
    human, a stale holding claim. Nothing blocking -> None.
    """
    question = engine.fetchone(
        """SELECT qa_id, question FROM qa WHERE task_id = %s AND status = 'OPEN'
           ORDER BY qa_id DESC LIMIT 1""",
        (task_id,),
    )
    if question is not None:
        return {"kind": "open_question", "text": question["question"],
                "ref": f"qa #{question['qa_id']}"}
    review = engine.fetchone(
        """SELECT review_id, phase FROM reviews WHERE task_id = %s AND verdict = 'FAIL'
           ORDER BY review_id DESC LIMIT 1""",
        (task_id,),
    )
    if review is not None:
        return {"kind": "failed_review",
                "text": f"review {review['review_id']} FAILED on phase {review['phase']!r}",
                "ref": f"review #{review['review_id']}"}
    held = engine.fetchone(
        """SELECT decision_id, gate, verdict FROM decisions
           WHERE task_id = %s AND status = 'HELD' ORDER BY decision_id DESC LIMIT 1""",
        (task_id,),
    )
    if held is not None:
        return {"kind": "held_decision",
                "text": f"gate {held['gate']!r} awaits a human decision "
                f"(filled {held['verdict']!r}, not yet released)",
                "ref": f"decision #{held['decision_id']}"}
    stale = engine.fetchone(
        """SELECT c.claim_id, c.worker_id, c.phase FROM claims c
           LEFT JOIN agents a ON a.agent_id = c.worker_id
           WHERE c.task_id = %s AND c.status = 'STALE'
           ORDER BY c.claim_id DESC LIMIT 1""",
        (task_id,),
    )
    if stale is not None:
        return {"kind": "stale_claim",
                "text": f"claim {stale['claim_id']} by {stale['worker_id']} "
                f"on phase {stale['phase']!r} went stale",
                "ref": f"claim #{stale['claim_id']}"}
    return None


def _next_action(engine: Engine, task: dict[str, Any]) -> str:
    """The task's next action, from the form's order and the release state."""
    if task["status"] == "DELIVERED":
        return "delivered — nothing further"
    if task["status"] == "CANCEL":
        return "cancelled — nothing further"
    held = engine.fetchone(
        """SELECT gate FROM decisions WHERE task_id = %s AND status = 'HELD'
           ORDER BY decision_id ASC LIMIT 1""",
        (task["task_id"],),
    )
    if held is not None:
        return f"awaiting a human decision on gate {held['gate']!r}"
    if task["status"] == "DONE":
        return "awaiting delivery approval (prepare_delivery, then the human's one decision)"
    form = engine.fetchone(
        "SELECT phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if form is None:
        return "unknown form — cannot tell the next phase"
    # phases is stored as TEXT JSON (design §3.1): parse it at the fetch site.
    names = _phase_names(parse_json_fields(form, "phases"))
    if task["phase"] not in names:
        return f"at unknown phase {task['phase']!r}"
    index = names.index(task["phase"])
    if index + 1 >= len(names):
        return "at the form's last phase"
    return f"move to phase {names[index + 1]!r}"


def _acceptance_outcome(engine: Engine, task: dict[str, Any]) -> dict[str, Any]:
    """What the task's acceptance looks like so far: the form's done
    criteria plus the gate verdicts recorded (decisions + reviews)."""
    form = engine.fetchone(
        "SELECT done_criteria FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    criteria = (form or {}).get("done_criteria") or {}
    decisions = engine.fetchall(
        """SELECT gate, verdict, status FROM decisions WHERE task_id = %s
           ORDER BY decision_id""",
        (task["task_id"],),
    )
    reviews = engine.fetchall(
        """SELECT phase, verdict FROM reviews WHERE task_id = %s
           ORDER BY review_id""",
        (task["task_id"],),
    )
    return {
        "done_criteria": criteria,
        "decisions": [
            {"gate": row["gate"], "verdict": row["verdict"], "status": row["status"]}
            for row in decisions
        ],
        "reviews": [
            {"phase": row["phase"], "verdict": row["verdict"]} for row in reviews
        ],
    }


def _review_trace(engine: Engine, task_id: str) -> dict[str, Any]:
    """At IN_REVIEW: the worker's method + case-derivation trace alongside
    the diff summary. The method is the worklog; the trace is the review
    findings; the diff summary is the impl-commit SHAs (TEST_ excluded)."""
    worklog = engine.fetchall(
        """SELECT agent_id, entry, created_at FROM worklog WHERE task_id = %s
           ORDER BY worklog_id DESC LIMIT 10""",
        (task_id,),
    )
    findings: list[dict[str, Any]] = []
    for review in engine.fetchall(
        """SELECT review_id, phase, verdict, findings FROM reviews
           WHERE task_id = %s ORDER BY review_id""",
        (task_id,),
    ):
        for finding in parse_json(review.get("findings")) or []:
            findings.append({"review_id": review["review_id"],
                             "phase": review["phase"],
                             "review_verdict": review["verdict"],
                             "finding": finding})
    impl = _commit_list(engine, task_id, "impl-commits")
    test_shas = set(_commit_list(engine, task_id, "TEST_-commits")) | set(_commit_list(engine, task_id, "test-commits"))
    return {
        "method": [
            {"agent_id": row["agent_id"], "entry": row["entry"],
             "at": epoch_to_iso(row["created_at"]) if row.get("created_at") is not None else None}
            for row in worklog
        ],
        "trace": findings,
        "diff_summary": {
            "impl_commits": impl,
            "cherry_pick": [sha for sha in impl if sha not in test_shas],
            "test_commits_excluded": sorted(test_shas),
        },
    }


def compose_summary(engine: Engine, project_id: str | None = None) -> list[dict[str, Any]]:
    """Compose the control-plane summary from the DB.

    One entry per task (newest first): purpose, status, acceptance
    outcome, key blocker / risk, next action, report link. At IN_REVIEW
    the entry also carries the review trace (method + findings + diff
    summary). The app composes; it does not judge.
    """
    tasks = engine.fetchall(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal
           FROM tasks
           """ + ("WHERE project_id = %s " if project_id is not None else "") + """
           ORDER BY created_at DESC""",
        [project_id] if project_id is not None else [],
    )
    out: list[dict[str, Any]] = []
    for task in tasks:
        entry: dict[str, Any] = {
            "task_id": task["task_id"],
            "purpose": task.get("goal"),
            "status": task["status"],
            "phase": task["phase"],
            "form_id": task["form_id"],
            "form_version": task["form_version"],
            "acceptance_outcome": _acceptance_outcome(engine, task),
            "blocker": _blocker(engine, task["task_id"]),
            "next_action": _next_action(engine, task),
            "report_link": f"/tasks/{task['task_id']}",
        }
        if task["status"] in ("IN_REVIEW", "WAITING_FOR_REVIEW"):
            entry["review_trace"] = _review_trace(engine, task["task_id"])
        out.append(entry)
    return out


def render_summary_html(summary: list[dict[str, Any]]) -> str:
    """Render the composed summary as HTML (the board's /summary page)."""
    parts = ["<h1>Control-plane summary</h1>",
             "<p>The app composes this from the DB; it does not judge. "
             "Judge from the summary; if you cannot, tell the plane to do it.</p>"]
    if not summary:
        parts.append("<p>No tasks yet.</p>")
        return "\n".join(parts)
    for entry in summary:
        parts.append("<section>")
        parts.append(
            f"<h2><a href=\"{html.escape(entry['report_link'])}\">"
            f"{html.escape(entry['task_id'])}</a> — "
            f"{html.escape(entry['status'])} / {html.escape(entry['phase'])}</h2>"
        )
        parts.append(f"<p><strong>Purpose:</strong> {html.escape(entry['purpose'] or '')}</p>")
        blocker = entry.get("blocker")
        if blocker is not None:
            parts.append(
                f"<p><strong>Blocker / risk:</strong> "
                f"{html.escape(blocker['text'])} ({html.escape(blocker['ref'])})</p>"
            )
        else:
            parts.append("<p><strong>Blocker / risk:</strong> none recorded</p>")
        parts.append(f"<p><strong>Next action:</strong> {html.escape(entry['next_action'])}</p>")
        outcome = entry["acceptance_outcome"]
        decisions = ", ".join(
            f"{d['gate']}={d['verdict']} ({d['status']})"
            for d in outcome["decisions"]
        ) or "none"
        reviews = ", ".join(
            f"{r['phase']}={r['verdict']}" for r in outcome["reviews"]
        ) or "none"
        parts.append(f"<p><strong>Acceptance:</strong> decisions: {html.escape(decisions)}; "
                     f"reviews: {html.escape(reviews)}</p>")
        trace = entry.get("review_trace")
        if trace is not None:
            parts.append("<details><summary>Review trace (method + findings + diff)</summary>")
            method = "<br>".join(
                f"{html.escape(item['agent_id'] or '')}: {html.escape(item['entry'])}"
                for item in trace["method"]
            ) or "no worklog entries"
            parts.append(f"<p><strong>Worker's method (worklog):</strong><br>{method}</p>")
            findings = "<br>".join(
                html.escape(json.dumps(item["finding"]))
                for item in trace["trace"]
            ) or "no findings recorded"
            parts.append(f"<p><strong>Case-derivation trace (findings):</strong><br>{findings}</p>")
            diff = trace["diff_summary"]
            parts.append(
                f"<p><strong>Diff summary:</strong> cherry-pick "
                f"{html.escape(', '.join(diff['cherry_pick']) or 'none')}; "
                f"TEST_ excluded {html.escape(', '.join(diff['test_commits_excluded']) or 'none')}</p>"
            )
            parts.append("</details>")
        parts.append("</section>")
    return "\n".join(parts)
