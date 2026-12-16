"""The board — the app's live UI (design §5.4, Layer 5, feature 17).

Server-side rendered (Layer 3 Q3: static rendered, not a dynamic UI with
API calls). The task list loads all but shows paginated, with filter;
living workers are shown; the task detail page is lazy-loaded (a separate
page, not pre-rendered); related files (artifacts, worklog, qa, audit
trail) are folded by default and opened by button — as <details> elements,
the server-side rendering of "folded by default" (no JS, no API calls; a
JS modal would be a small change if the user wants one). No evidence /
test-result display (he does not manually read them). The audit trail is
kept, as a simple list — its form is TBD (Layer 3 Q3).

The board is the human's action surface for gates, releases, and
spawning: gate forms, release actions, and spawn buttons all hit the app
(the tools), never files. Submit rule (hardcoded): forms write only on
explicit Submit, no autosave; one Submit = whole batch. Serve binding
(127.0.0.1 only) still applies, now to a real server.

The board reads live from the DB on every request — it never serves
cached state. If the DB is unreachable it answers 503 (app down, fail
closed) instead of showing stale data (Layer 3 Q8).
"""

from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from workflow_app.config import Config, load_config as load_env_config
from workflow_app.audit import record_audit
from workflow_app.db import Engine, connect, epoch_to_iso, now_epoch, parse_json_fields, use_actor
from workflow_app.stale import park_task, resume_task, touch_task
from workflow_app.human import fill_decision, pending_gates, release_decision
from workflow_app.plane import spawn as spawn_tool
from workflow_app.summary import compose_summary, render_summary_html

# The board's page size (the list loads all, shows paginated).
DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 100

# Terminal statuses (a migration warning only concerns incomplete tasks).
TERMINAL_STATUSES = ("DONE", "DELIVERED", "CANCEL")


def _escape(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _page(title: str, body: str, active: str = "") -> bytes:
    """One server-rendered page: left menu bar + content, no JS, no API calls.

    Follows the ui_design board design system: canvas #F6F8FB, white
    panels, accent #3B82F6, secondary #6366F1, Inter + JetBrains Mono.
    The left menu bar is 240px with three menus — Dashboard, Projects,
    Setting — and the active menu is the accent color. `active` is the
    menu key ("dashboard", "projects", "setting"; "" marks nothing)."""
    def _nav(key: str, href: str, label: str) -> str:
        cls = ' class="active"' if key == active else ""
        return f'<a href="{href}"{cls}>{label}</a>'
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>{_escape(title)} — workflow board</title>
<style>
body {{ font-family: Inter, system-ui, -apple-system, "Segoe UI", sans-serif; background: #F6F8FB; color: #1E293B; margin: 0; font-size: 14px; line-height: 1.45; }}
.layout {{ display: flex; gap: 0; min-height: 100vh; }}
.sidebar {{ width: 240px; flex-shrink: 0; background: #FFFFFF; border-right: 1px solid #E2E8F0; padding: 24px 16px; }}
.sidebar a {{ display: block; padding: 10px 12px; border-radius: 6px; color: #1E293B; text-decoration: none; font-size: 14px; margin-bottom: 4px; }}
.sidebar a.active {{ color: #3B82F6; font-weight: 600; border-left: 3px solid #3B82F6; }}
main {{ flex: 1; min-width: 0; padding: 24px 32px; max-width: 1280px; }}
h1 {{ font-size: 24px; font-weight: 600; letter-spacing: -0.01em; margin: 0 0 24px; }}
h2 {{ font-size: 20px; font-weight: 600; letter-spacing: -0.01em; margin: 0 0 8px; }}
p {{ line-height: 1.6; }}
a {{ color: #3B82F6; }}
code {{ font-family: "JetBrains Mono", ui-monospace, monospace; font-size: 13px; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid #E2E8F0; padding: 0.5em 0.75em; text-align: left; font-variant-numeric: tabular-nums; }}
.warning {{ background: #fff3cd; border: 1px solid #cc9; padding: 0.5em; }}
section {{ margin-bottom: 1.5em; }}
input[type="submit"] {{ background: #3B82F6; color: #FFFFFF; border: none; border-radius: 6px; padding: 8px 16px; font-size: 14px; font-weight: 500; cursor: pointer; }}
input[type="submit"]:hover {{ opacity: 0.9; }}
select, input[type="text"] {{ padding: 8px; border: 1px solid #E2E8F0; border-radius: 6px; font-size: 14px; background: #FFFFFF; color: #1E293B; }}
select:focus, input:focus {{ outline: 2px solid #3B82F6; outline-offset: 1px; }}
a:focus-visible {{ outline: 2px solid #3B82F6; outline-offset: 2px; }}
.tabs {{ display: flex; gap: 24px; border-bottom: 1px solid #E2E8F0; margin-bottom: 24px; }}
.tabs a {{ display: block; padding: 8px 2px; color: #64748B; text-decoration: none; font-weight: 500; }}
.tabs a.active {{ color: #3B82F6; border-bottom: 2px solid #3B82F6; }}
.version-ok {{ background: #F0FDF4; border: 1px solid #BBF7D0; color: #166534; padding: 12px 16px; border-radius: 8px; }}
.version-bad {{ background: #FEF2F2; border: 1px solid #FECACA; color: #991B1B; padding: 12px 16px; border-radius: 8px; }}
pre {{ background: #F6F8FB; border: 1px solid #E2E8F0; border-radius: 8px; padding: 12px 16px; font-family: "JetBrains Mono", ui-monospace, monospace; font-size: 13px; white-space: pre-wrap; }}
.panel {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-top: 4px solid #3B82F6; border-radius: 8px; padding: 16px 24px 24px; }}
.panel-project {{ border-top-color: #6366F1; }}
.scope-chip {{ display: inline-block; font-size: 13px; font-weight: 600; padding: 2px 10px; border-radius: 999px; border: 1px solid #3B82F6; color: #3B82F6; }}
.scope-chip-project {{ border-color: #6366F1; color: #6366F1; }}
.panel .supporting {{ font-size: 13px; color: #64748B; }}
</style></head>
<body>
<div class="layout">
<nav class="sidebar">{_nav("dashboard", "/", "Dashboard")}{_nav("projects", "/projects", "Projects")}
{_nav("setting", "/settings", "Setting")}</nav>
<main>
<h1>{_escape(title)}</h1>
{body}
</main>
</div>
</body>
</html>""".encode("utf-8")


def _this_node_id(config: Config) -> str | None:
    """This node's install-generated id (the run dir's node_id file)."""
    node_file = Path(config.run_dir) / "node_id"
    if not node_file.is_file():
        return None
    value = node_file.read_text(encoding="utf-8").strip()
    return value or None


def _living_workers(engine: Engine) -> list[dict[str, Any]]:
    """Workers with a live heartbeat (within ladder.stale_after, default 30 min)."""
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' AND config_key = %s",
        ("ladder.stale_after",),
    )
    try:
        stale_after = int(row["config_value"]) if row is not None else 30
    except (TypeError, ValueError):
        stale_after = 30
    # Epoch seconds (design §3.1): the liveness window is plain arithmetic.
    threshold = now_epoch() - stale_after * 60
    return engine.fetchall(
        """SELECT agent_id, task_id, last_heartbeat FROM agents
           WHERE role = 'worker' AND last_heartbeat IS NOT NULL
           AND last_heartbeat > %s
           ORDER BY last_heartbeat DESC""",
        (threshold,),
    )


def _migration_warning(engine: Engine) -> str:
    """The board warning (Layer 1 Q4): a migration happened while tasks
    are still incomplete — the operator may choose not to start a new task
    until all old-version tasks complete."""
    rows = engine.fetchall(
        """SELECT t.task_id, t.form_id, t.form_version, f.latest
           FROM tasks t
           JOIN (SELECT form_id, MAX(form_version) AS latest FROM forms
                 GROUP BY form_id) f ON f.form_id = t.form_id
           WHERE t.status NOT IN ('DONE', 'DELIVERED', 'CANCEL')
           AND t.form_version < f.latest"""
    )
    if not rows:
        return ""
    names = ", ".join(
        f"{row['task_id']} (form {row['form_id']} v{row['form_version']}, "
        f"latest v{row['latest']})" for row in rows
    )
    return (
        "<p class=\"warning\"><strong>Migration warning:</strong> a form "
        "version changed while tasks are still incomplete — "
        f"{_escape(names)}. Consider not starting a new task until the "
        "old-version tasks complete.</p>"
    )


ALL_STATUSES = ("PLANNED", "IN_PROGRESS", "IN_REVIEW", "DONE",
                "DELIVERED", "CANCEL", "ON_STALE")
DEFAULT_STATUSES = tuple(s for s in ALL_STATUSES if s not in ("DELIVERED", "CANCEL"))


def _idle_text(last_action_at: Any) -> str:
    if last_action_at is None:
        return "—"
    seconds = max(0, now_epoch() - int(last_action_at))
    if seconds < 3600:
        return f"{seconds // 60}m idle"
    if seconds < 86400:
        return f"{seconds // 3600}h idle"
    return f"{seconds // 86400}d idle"


def _park_resume_form(task: dict[str, Any]) -> str:
    """Manual park/resume (design §5.8): park for eligible statuses,
    resume for parked; final statuses get neither."""
    task_id = _escape(task["task_id"])
    if task["status"] == "ON_STALE":
        return (f"<form method=\"post\" action=\"/tasks/{task_id}/resume\">"
                "<input type=\"submit\" value=\"Resume\"></form>")
    if task["status"] in ("PLANNED", "IN_PROGRESS", "IN_REVIEW", "DONE"):
        return (f"<form method=\"post\" action=\"/tasks/{task_id}/park\">"
                "<input type=\"submit\" value=\"Park (ON_STALE)\"></form>")
    return ""


def _task_list_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """The task list: status multi-select filter (default excludes
    DELIVERED and CANCEL), ordered by last_action_at desc so parked
    tasks sink; paginated; living workers shown."""
    raw_statuses = query.get("status")
    if raw_statuses:
        statuses = [s for s in raw_statuses if s in ALL_STATUSES] or list(DEFAULT_STATUSES)
    else:
        statuses = list(DEFAULT_STATUSES)
    form_id = (query.get("form_id") or [None])[0] or None
    project_id = (query.get("project_id") or [None])[0] or None
    try:
        page = max(1, int((query.get("page") or ["1"])[0]))
    except ValueError:
        page = 1
    try:
        per_page = min(MAX_PER_PAGE, max(1, int((query.get("per_page") or [str(DEFAULT_PER_PAGE)])[0])))
    except ValueError:
        per_page = DEFAULT_PER_PAGE
    where = ["status = ANY(%s)"]
    params: list[Any] = [statuses]
    if form_id is not None:
        where.append("form_id = %s")
        params.append(form_id)
    if project_id is not None:
        where.append("project_id = %s")
        params.append(project_id)
    tasks = engine.fetchall(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                  last_action_at
           FROM tasks
           WHERE """ + " AND ".join(where) + """
           ORDER BY last_action_at DESC NULLS LAST, created_at DESC""",
        params,
    )
    total = len(tasks)
    shown = tasks[(page - 1) * per_page: page * per_page]
    options = "".join(
        f"<option value=\"{s}\"{' selected' if s in statuses else ''}>{s}</option>"
        for s in ALL_STATUSES
    )
    parts = [_migration_warning(engine)]
    parts.append(
        "<form method=\"get\">"
        f"Status <select name=\"status\" multiple size=\"{len(ALL_STATUSES)}\">{options}</select> "
        "Form <input name=\"form_id\" value=\"" + _escape(form_id or "") + "\"> "
        "Project <input name=\"project_id\" value=\"" + _escape(project_id or "") + "\"> "
        "<input type=\"submit\" value=\"Filter\"></form>"
        "<p class=\"supporting\">Default filter excludes DELIVERED and "
        "CANCEL; ordered by last action, newest first.</p>"
    )
    parts.append(f"<p>{total} task(s), page {page} (showing {len(shown)}).</p>")
    parts.append(
        "<table><tr><th>Task</th><th>Status</th><th>Phase</th>"
        "<th>Form</th><th>Project</th><th>Last action</th><th>Goal</th>"
        "<th>Action</th></tr>"
    )
    for task in shown:
        parts.append(
            f"<tr><td><a href=\"/tasks/{_escape(task['task_id'])}\">"
            f"{_escape(task['task_id'])}</a></td>"
            f"<td>{_escape(task['status'])}</td><td>{_escape(task['phase'])}</td>"
            f"<td>{_escape(task['form_id'])} v{task['form_version']}</td>"
            f"<td>{_escape(task['project_id'])}</td>"
            f"<td>{_escape(epoch_to_iso(task['last_action_at']) or '—')} "
            f"({_idle_text(task.get('last_action_at'))})</td>"
            f"<td>{_escape(task['goal'] or '')}</td>"
            f"<td>{_park_resume_form(task)}</td></tr>"
        )
    parts.append("</table>")
    if total > page * per_page:
        parts.append(f"<p><a href=\"/?page={page + 1}\">Next page</a></p>")
    if page > 1:
        parts.append(f"<p><a href=\"/?page={page - 1}\">Previous page</a></p>")
    workers = _living_workers(engine)
    parts.append("<h2>Living workers</h2>")
    if workers:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(w['agent_id'])} — task {_escape(w['task_id'] or '')}</li>"
            for w in workers
        ) + "</ul>")
    else:
        parts.append("<p>No living workers.</p>")
    return "\n".join(parts)


def _phase_stepper(engine: Engine, task: dict[str, Any]) -> str:
    """Phase sequence chart (design §5.5): the recorded form's phases in
    order — completed marked, current highlighted, upcoming ahead, gate
    points marked — with the task status alongside."""
    form = engine.fetchone(
        "SELECT phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if form is None:
        return "<p>Unknown form.</p>"
    entries = parse_json_fields(form, "phases").get("phases") or []
    names = [entry.get("phase") for entry in entries]
    current = names.index(task["phase"]) if task["phase"] in names else -1
    chips = []
    for index, entry in enumerate(entries):
        if index < current:
            state, mark = "done", "completed"
        elif index == current:
            state, mark = "current", "current"
        else:
            state, mark = "upcoming", "upcoming"
        gate = entry.get("gate")
        gate_html = f"<div class=\"seq-gate\">gate: {_escape(gate)}</div>" if gate else ""
        chips.append(
            f"<div class=\"seq-step seq-{state}\">"
            f"<div class=\"seq-phase\">{_escape(entry.get('phase'))}</div>"
            f"<div class=\"seq-status\">{_escape(entry.get('status') or '')} · {mark}</div>"
            f"{gate_html}</div>"
        )
        if index < len(entries) - 1:
            chips.append("<div class=\"seq-arrow\">→</div>")
    return (
        f"<p><strong>Status:</strong> {_escape(task['status'])}"
        + (f" — parked, {_idle_text(task.get('last_action_at'))}"
           if task["status"] == "ON_STALE" else "")
        + "</p><div class=\"seq-chart\">" + "".join(chips) + "</div>"
    )


def _render_markdown(text: str) -> str:
    """Minimal, safe markdown rendering for the artifact modal: headings,
    bold, inline code, lists, code fences, paragraphs. Everything is
    escaped first; no raw HTML passes through."""
    import re

    out: list[str] = []
    in_code = False
    in_list = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("```"):
            if in_list:
                out.append("</ul>"); in_list = False
            out.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            out.append(_escape(line))
            continue
        stripped = line.strip()
        if not stripped:
            if in_list:
                out.append("</ul>"); in_list = False
            continue
        def inline(value: str) -> str:
            value = _escape(value)
            value = re.sub(r"`([^`]+)`", r"<code>\1</code>", value)
            value = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", value)
            return value
        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            if in_list:
                out.append("</ul>"); in_list = False
            level = len(heading.group(1)) + 1
            out.append(f"<h{level}>{inline(heading.group(2))}</h{level}>")
        elif re.match(r"^[-*]\s+", stripped):
            if not in_list:
                out.append("<ul>"); in_list = True
            out.append(f"<li>{inline(re.sub(r'^[-*]\\s+', '', stripped))}</li>")
        else:
            if in_list:
                out.append("</ul>"); in_list = False
            out.append(f"<p>{inline(stripped)}</p>")
    if in_list:
        out.append("</ul>")
    if in_code:
        out.append("</pre>")
    return "\n".join(out)


def _artifact_content_html(engine: Engine, task_id: str, artifact_id: int,
                           node_id: str | None) -> tuple[int, str]:
    """Lazy-loaded artifact body for the modal: rendered markdown when
    the content_ref is a readable file inside the project's repo on this
    node; the recorded reference otherwise (never invented content)."""
    row = engine.fetchone(
        """SELECT a.name, a.phase, a.kind, a.content_ref, t.project_id
           FROM artifacts a JOIN tasks t ON t.task_id = a.task_id
           WHERE a.artifact_id = %s AND a.task_id = %s""",
        (artifact_id, task_id),
    )
    if row is None:
        return 404, "<p>No such artifact.</p>"
    head = (f"<h2>{_escape(row['name'])}</h2>"
            f"<p class=\"supporting\">phase {_escape(row['phase'] or '')} · "
            f"{_escape(row['kind'] or '')} · ref <code>{_escape(row['content_ref'] or '')}</code></p>")
    ref = (row.get("content_ref") or "").strip()
    # Commit-list artifacts store a JSON list of SHAs.
    try:
        parsed = json.loads(ref)
    except ValueError:
        parsed = None
    if isinstance(parsed, list):
        items = "".join(f"<li><code>{_escape(item)}</code></li>" for item in parsed)
        return 200, head + f"<ul>{items}</ul>"
    location = engine.fetchone(
        """SELECT repo FROM project_locations
           WHERE project_id = %s AND node_id = %s""",
        (row["project_id"], node_id),
    ) if node_id else None
    if location and location.get("repo") and ref:
        repo = Path(location["repo"]).resolve()
        candidate = (repo / ref).resolve() if not Path(ref).is_absolute() else Path(ref).resolve()
        if candidate.is_file() and repo in candidate.parents:
            text = candidate.read_text(encoding="utf-8", errors="replace")[:200_000]
            return 200, head + _render_markdown(text)
    return 200, head + ("<p>The artifact content is not a readable file in "
                        "this node's repo — the recorded reference above is "
                        "what the app holds.</p>")


def _slots_html(engine: Engine, task: dict[str, Any]) -> str:
    """Human slots (Qn / Fn / Dn): editable, one Submit writes the batch
    and releases it. No autosave. Submitting on a parked task resumes it."""
    task_id = task["task_id"]
    fields: list[str] = []
    questions = engine.fetchall(
        "SELECT qa_id, question, answer, status FROM qa WHERE task_id = %s ORDER BY qa_id",
        (task_id,),
    )
    for index, row in enumerate(questions, 1):
        fields.append(
            f"<p><label>Q{index} ({_escape(row['status'])}): "
            f"{_escape(row['question'])}<br>"
            f"<input type=\"text\" name=\"qa_{row['qa_id']}\" "
            f"value=\"{_escape(row.get('answer') or '')}\" size=\"80\"></label></p>"
        )
    reviews = engine.fetchall(
        "SELECT review_id, phase, findings FROM reviews WHERE task_id = %s ORDER BY review_id",
        (task_id,),
    )
    for row in reviews:
        findings = parse_json_fields(row, "findings").get("findings") or []
        for index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            ref = str(finding.get("finding") or index)
            label = ref if ref.startswith("F") else f"F{ref}"
            fields.append(
                f"<p><label>{_escape(label)} (review #{row['review_id']}, "
                f"phase {_escape(row['phase'] or '')}): "
                f"{_escape(finding.get('text') or '')}<br>"
                f"Verdict <input type=\"text\" name=\"fn_{row['review_id']}_{index}\" "
                f"value=\"{_escape(finding.get('verdict') or '')}\"></label></p>"
            )
    decisions = engine.fetchall(
        """SELECT decision_id, gate, verdict, status FROM decisions
           WHERE task_id = %s ORDER BY decision_id""",
        (task_id,),
    )
    for index, row in enumerate(decisions, 1):
        fields.append(
            f"<p><label>D{index} — gate {_escape(row['gate'])} "
            f"({_escape(row['status'])}): verdict "
            f"<input type=\"text\" name=\"dn_{row['decision_id']}\" "
            f"value=\"{_escape(row['verdict'])}\"></label></p>"
        )
    if not fields:
        return ""
    return (
        "<h2>Human slots (Qn / Fn / Dn)</h2>"
        "<p>Edit and Submit once — the batch is written and released "
        "together. No autosave."
        + (" Submitting resumes this parked task." if task["status"] == "ON_STALE" else "")
        + "</p>"
        f"<form method=\"post\" action=\"/tasks/{_escape(task_id)}/slots\">"
        + "".join(fields)
        + "<input type=\"submit\" value=\"Submit slots\"></form>"
    )


def _submit_slots(engine: Engine, task_id: str, form: dict[str, str]) -> None:
    """Write the slot batch and release it (one transaction).

    Qn: answer stored, status ANSWERED, worker notified by a RELEASED
    inbox entry (answers by notice). Fn: finding verdict updated; a
    DEFER verdict goes through the release machine as a waiver decision
    (fill + release). Dn: a changed verdict is a new decision through
    the release machine (fill + release, superseding the old). The
    submit is a human touch: a parked task resumes.
    """
    use_actor("human")
    task = engine.fetchone(
        "SELECT task_id, status FROM tasks WHERE task_id = %s", (task_id,)
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r}")
    with engine.transaction():
        for key, value in form.items():
            value = value.strip()
            if key.startswith("qa_") and value:
                qa_id = int(key[3:])
                row = engine.fetchone(
                    "SELECT question, answer FROM qa WHERE qa_id = %s AND task_id = %s",
                    (qa_id, task_id),
                )
                if row is None or (row.get("answer") or "") == value:
                    continue
                engine.execute(
                    "UPDATE qa SET answer = %s, status = 'ANSWERED' WHERE qa_id = %s",
                    (value, qa_id),
                )
                engine.execute(
                    """INSERT INTO inbox (task_id, sender, recipient_role,
                                          message_type, body, status, created_at)
                       VALUES (%s, 'human', 'worker', 'qa_answer', %s,
                               'RELEASED', %s)""",
                    (task_id, json.dumps({"qa_id": qa_id, "question": row["question"],
                                          "answer": value}), now_epoch()),
                )
            elif key.startswith("fn_") and value:
                _, review_id, index = key.split("_", 2)
                review = engine.fetchone(
                    "SELECT findings FROM reviews WHERE review_id = %s AND task_id = %s",
                    (int(review_id), task_id),
                )
                if review is None:
                    continue
                findings = parse_json_fields(review, "findings").get("findings") or []
                idx = int(index)
                if idx >= len(findings) or not isinstance(findings[idx], dict):
                    continue
                if (findings[idx].get("verdict") or "") == value:
                    continue
                findings[idx]["verdict"] = value
                engine.execute(
                    "UPDATE reviews SET findings = %s WHERE review_id = %s",
                    (json.dumps(findings), int(review_id)),
                )
                if value == "DEFER":
                    ref = str(findings[idx].get("finding") or idx)
                    fill_decision(engine, task_id, f"waive:{review_id}:{ref}",
                                  "WAIVE", decided_by="human", release=True)
            elif key.startswith("dn_") and value:
                decision_id = int(key[3:])
                row = engine.fetchone(
                    "SELECT gate, verdict FROM decisions WHERE decision_id = %s AND task_id = %s",
                    (decision_id, task_id),
                )
                if row is None or row["verdict"] == value:
                    continue
                fill_decision(engine, task_id, row["gate"], value,
                              decided_by="human", release=True)
        touch_task(engine, task_id, "human")
        record_audit(engine, "task", task_id, "slots:submit", "human")



def _task_detail_html(engine: Engine, task_id: str,
                      node_id: str | None = None) -> tuple[int, str]:
    """The task detail screen (design §5.5): phase sequence chart,
    artifacts collapsed opening in a modal (lazy-loaded), human slots
    editable with one Submit. Viewing a parked task is not a touch."""
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                  created_at, updated_at, last_action_at FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        return 404, f"<p>No such task: {_escape(task_id)}</p>"
    parts = [
        f"<p><strong>Status:</strong> {_escape(task['status'])} — "
        f"<strong>Phase:</strong> {_escape(task['phase'])} — "
        f"<strong>Form:</strong> {_escape(task['form_id'])} v{task['form_version']} — "
        f"<strong>Project:</strong> {_escape(task['project_id'])} — "
        f"<strong>Last action:</strong> "
        f"{_escape(epoch_to_iso(task['last_action_at']) or '—')} "
        f"({_idle_text(task.get('last_action_at'))})</p>",
        f"<p><strong>Goal:</strong> {_escape(task.get('goal') or '')}</p>",
        _park_resume_form(task),
        "<h2>Phases</h2>", _phase_stepper(engine, task),
    ]
    claim = engine.fetchone(
        """SELECT claim_id, worker_id, phase, status FROM claims WHERE task_id = %s
           AND status IN ('DECLARED', 'EXECUTING') ORDER BY claim_id DESC LIMIT 1""",
        (task_id,),
    )
    if claim is not None:
        parts.append(
            f"<p><strong>Holding claim:</strong> #{claim['claim_id']} by "
            f"{_escape(claim['worker_id'] or '')} on phase "
            f"{_escape(claim['phase'] or '')} ({_escape(claim['status'])})</p>"
        )
    decisions = engine.fetchall(
        """SELECT decision_id, gate, verdict, decided_by, status, expires_at
           FROM decisions WHERE task_id = %s ORDER BY decision_id""",
        (task_id,),
    )
    parts.append("<h2>Gate verdicts</h2>")
    if decisions:
        parts.append("<ul>" + "".join(
            f"<li>decision #{row['decision_id']}: gate {_escape(row['gate'])} = "
            f"{_escape(row['verdict'])} ({_escape(row['status'])})"
            + (f", expires {_escape(epoch_to_iso(row['expires_at']))}" if row.get("expires_at") else "")
            + "</li>"
            for row in decisions
        ) + "</ul>")
    else:
        parts.append("<p>No decisions recorded.</p>")
    reviews = engine.fetchall(
        """SELECT review_id, phase, reviewer, verdict FROM reviews
           WHERE task_id = %s ORDER BY review_id""",
        (task_id,),
    )
    if reviews:
        parts.append("<ul>" + "".join(
            f"<li>review #{row['review_id']}: phase {_escape(row['phase'] or '')} = "
            f"{_escape(row['verdict'] or 'pending')}</li>"
            for row in reviews
        ) + "</ul>")
    # Human slots (Qn / Fn / Dn), one Submit for the batch.
    slots = _slots_html(engine, task)
    if slots:
        parts.append(slots)
    # The gate form for the current phase's human-decision gate (if any).
    form = engine.fetchone(
        "SELECT gates, phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if form is not None:
        form = parse_json_fields(form, "gates", "phases")
    gate_name = None
    gate_verdicts: list[str] = []
    if form is not None:
        entry = next(
            (item for item in form.get("phases") or []
             if item.get("phase") == task["phase"]),
            None,
        )
        if entry is not None:
            gate_name = entry.get("gate")
            gate = next(
                (item for item in form.get("gates") or []
                 if item.get("gate") == gate_name),
                None,
            )
            if gate is not None and gate.get("type") == "human decision":
                gate_verdicts = list(gate.get("verdicts") or [])
    if gate_name is not None and gate_verdicts:
        options = "".join(
            f"<option value=\"{_escape(v)}\">{_escape(v)}</option>" for v in gate_verdicts
        )
        parts.append(
            f"<h2>Gate form — {_escape(gate_name)}</h2>"
            "<p>One Submit = the whole batch (fill + release). No autosave.</p>"
            "<form method=\"post\" action=\"/decisions\">"
            f"<input type=\"hidden\" name=\"task_id\" value=\"{_escape(task_id)}\">"
            f"<input type=\"hidden\" name=\"gate\" value=\"{_escape(gate_name)}\">"
            f"Verdict <select name=\"verdict\">{options}</select> "
            "Decided by <input name=\"decided_by\" value=\"human\"> "
            "Expires at (ISO, optional) <input name=\"expires_at\"> "
            "<input type=\"submit\" value=\"Submit\"></form>"
        )
    elif gate_name is not None:
        parts.append(
            f"<p>Current phase's gate {_escape(gate_name)} is not a human "
            "decision — no gate form here.</p>"
        )
    parts.append(
        "<h2>Spawn</h2>"
        "<form method=\"post\" action=\"/tasks/" + _escape(task_id) + "/spawn\">"
        f"<input type=\"hidden\" name=\"phase\" value=\"{_escape(task['phase'])}\">"
        "<input type=\"submit\" value=\"Spawn a worker for this phase\"></form>"
    )
    # Artifacts: collapsed list; click opens rendered markdown in a
    # modal, lazy-loaded from the artifact endpoint.
    artifacts = engine.fetchall(
        """SELECT artifact_id, name, phase, kind, content_ref FROM artifacts
           WHERE task_id = %s ORDER BY artifact_id""",
        (task_id,),
    )
    parts.append("<h2>Artifacts</h2>")
    if artifacts:
        parts.append("<ul>" + "".join(
            f"<li><button type=\"button\" class=\"artifact-open\" "
            f"data-url=\"/tasks/{_escape(task_id)}/artifacts/{row['artifact_id']}\">"
            f"{_escape(row['name'])}</button> — phase {_escape(row['phase'] or '')} "
            f"({_escape(row['kind'] or '')})</li>"
            for row in artifacts
        ) + "</ul>")
        parts.append(
            "<dialog id=\"artifact-modal\"><div id=\"artifact-body\">"
            "<p>Loading…</p></div>"
            "<form method=\"dialog\"><input type=\"submit\" value=\"Close\"></form>"
            "</dialog>"
            "<script>"
            "document.querySelectorAll('.artifact-open').forEach(function(b){"
            "b.addEventListener('click',function(){"
            "var d=document.getElementById('artifact-modal');"
            "var body=document.getElementById('artifact-body');"
            "body.innerHTML='<p>Loading…</p>';d.showModal();"
            "fetch(b.dataset.url).then(function(r){return r.text();})"
            ".then(function(t){body.innerHTML=t;})"
            ".catch(function(e){body.innerHTML='<p>Failed to load: '+e+'</p>';});"
            "});});"
            "</script>"
        )
    else:
        parts.append("<p>No artifacts recorded.</p>")
    worklog = engine.fetchall(
        """SELECT agent_id, entry, created_at FROM worklog WHERE task_id = %s
           ORDER BY worklog_id DESC LIMIT 20""",
        (task_id,),
    )
    parts.append("<details><summary>Worklog</summary>")
    if worklog:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(row['agent_id'] or '')}: {_escape(row['entry'])}</li>"
            for row in worklog
        ) + "</ul>")
    else:
        parts.append("<p>No worklog entries.</p>")
    parts.append("</details>")
    questions = engine.fetchall(
        """SELECT question, answer, status FROM qa WHERE task_id = %s ORDER BY qa_id""",
        (task_id,),
    )
    parts.append("<details><summary>Questions (qa)</summary>")
    if questions:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(row['question'])} — {html.escape(row['status'])}"
            + (f": {_escape(row['answer'])}" if row.get("answer") else "")
            + "</li>"
            for row in questions
        ) + "</ul>")
    else:
        parts.append("<p>No questions.</p>")
    parts.append("</details>")
    audit = engine.fetchall(
        """SELECT action, actor, created_at FROM audit_trail
           WHERE entity = 'task' AND entity_id = %s
           ORDER BY audit_id DESC LIMIT 20""",
        (task_id,),
    )
    parts.append("<details><summary>Audit trail</summary>")
    if audit:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(epoch_to_iso(row['created_at'])) if row.get('created_at') is not None else ''} — {_escape(row['action'])} "
            f"by {_escape(row['actor'] or '')}</li>"
            for row in audit
        ) + "</ul>")
    else:
        parts.append("<p>No audit entries.</p>")
    parts.append("</details>")
    return 200, "\n".join(parts)



def _pending_gates_html(engine: Engine) -> str:
    """The gates inbox: HELD decisions with their context, and a release action."""
    gates = pending_gates(engine)
    if not gates:
        return "<p>No gates waiting for a human decision.</p>"
    parts = ["<table><tr><th>Decision</th><th>Task</th><th>Gate</th>"
             "<th>Verdict</th><th>By</th><th>Expires</th><th>Action</th></tr>"]
    for row in gates:
        parts.append(
            f"<tr><td>#{row['decision_id']}</td>"
            f"<td><a href=\"/tasks/{_escape(row['task_id'])}\">{_escape(row['task_id'])}</a></td>"
            f"<td>{_escape(row['gate'])}</td><td>{_escape(row['verdict'])}</td>"
            f"<td>{_escape(row['decided_by'] or '')}</td>"
            f"<td>{_escape(row['expires_at'] or '')}</td>"
            f"<td><form method=\"post\" action=\"/decisions/{row['decision_id']}/release\">"
            "<input type=\"submit\" value=\"Release\"></form></td></tr>"
        )
    parts.append("</table>")
    return "\n".join(parts)


def _dashboard_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """The Dashboard: the old contents first, as-is, in one page —
    Tasks, then Pending gates, then Summary, then Status. Same data,
    same tables; the old /decisions, /summary and /status URLs redirect
    to the matching section here."""
    return "\n".join([
        '<h2 id="tasks">Tasks</h2>',
        _task_list_html(engine, query),
        '<h2 id="gates">Pending gates</h2>',
        _pending_gates_html(engine),
        '<div id="summary">',
        render_summary_html(compose_summary(engine)),
        "</div>",
        '<h2 id="status">Status</h2>',
        _status_html(engine),
    ])


def _projects_list_html(engine: Engine, node_id: str | None = None) -> str:
    """Registered projects with per-project metrics (design §5.5): task
    counts by status, pending gates, last task activity, repo path +
    harness on this node, workflow version, guard/hook install status.
    No location on this node = not-on-this-node; metrics still show."""
    from workflow_app.bootstrap import guard_hook_installed

    projects = engine.fetchall(
        """SELECT p.project_id, p.name, p.workflow_version,
                  pl.repo, pl.harness
           FROM projects p
           LEFT JOIN project_locations pl
             ON pl.project_id = p.project_id AND pl.node_id = %s
           ORDER BY p.project_id""",
        (node_id,),
    )
    if not projects:
        return ("<h2>Registered projects</h2>"
                "<p>No projects registered yet.</p>")
    rows = []
    for project in projects:
        pid = project["project_id"]
        counts = {
            row["status"]: row["n"]
            for row in engine.fetchall(
                "SELECT status, COUNT(*) AS n FROM tasks WHERE project_id = %s "
                "GROUP BY status", (pid,))
        }
        counts_text = ", ".join(
            f"{status}: {counts[status]}" for status in ALL_STATUSES if status in counts
        ) or "no tasks"
        pending = engine.fetchone(
            """SELECT COUNT(*) AS n FROM decisions d
               JOIN tasks t ON t.task_id = d.task_id
               WHERE t.project_id = %s AND d.status = 'HELD'""", (pid,))
        last = engine.fetchone(
            "SELECT MAX(last_action_at) AS last_action FROM tasks WHERE project_id = %s",
            (pid,))
        repo, harness = project.get("repo"), project.get("harness")
        if not repo:
            location_text = "not on this node"
            guard_text = "not on this node"
        else:
            location_text = f"<code>{_escape(repo)}</code> ({_escape(harness or '')})"
            guard_text = ("installed" if harness and guard_hook_installed(harness, repo)
                          else "not installed")
        rows.append(
            f"<tr><td>{_escape(pid)}</td><td>{_escape(project.get('name') or '')}</td>"
            f"<td>{_escape(counts_text)}</td><td>{pending['n'] if pending else 0}</td>"
            f"<td>{_escape(epoch_to_iso(last['last_action']) or '—') if last else '—'}</td>"
            f"<td>{location_text}</td>"
            f"<td>{_escape(project.get('workflow_version') or '—')}</td>"
            f"<td>{guard_text}</td></tr>"
        )
    return (
        "<h2>Registered projects</h2>"
        "<table><tr><th>Project</th><th>Name</th><th>Tasks by status</th>"
        "<th>Pending gates</th><th>Last task activity</th>"
        "<th>Repo on this node</th><th>Workflow version</th>"
        "<th>Guard/hook</th></tr>" + "".join(rows) + "</table>"
    )


def _mcp_panel() -> str:
    """MCP registration (global): detected harnesses on this node with
    their register status and the registered entry, plus the register
    action (unchanged). One server serves all projects."""
    from workflow_app.bootstrap import harness_detected, mcp_registration_entry

    labels = {"claude": "Claude Code", "codex": "Codex"}
    config_ref = {"claude": "~/.claude.json mcpServers.workflow",
                  "codex": "~/.codex/config.toml mcp_servers.workflow"}
    rows = []
    for harness in ("claude", "codex"):
        detected = harness_detected(harness)
        entry = mcp_registration_entry(harness)
        entry_html = (
            f"<pre>{_escape(json.dumps(entry, indent=2))}</pre>"
            if entry is not None else "—"
        )
        rows.append(
            f"<tr><td>{labels[harness]}</td>"
            f"<td>{'detected' if detected else 'not detected'}</td>"
            f"<td>{'registered' if entry is not None else 'not registered'}</td>"
            f"<td><code>{config_ref[harness]}</code>{entry_html}</td></tr>"
        )
    return (
        '<div class="panel">'
        '<p><span class="scope-chip">Global</span></p>'
        "<h2>MCP registration (global)</h2>"
        "<p>The workflow MCP server is registered once, in the harness's "
        "global config. One server serves all projects, so no project is "
        "picked here. The harness reaches the app's MCP tools through this "
        "registration.</p>"
        "<table><tr><th>Harness</th><th>Detected on this node</th>"
        "<th>MCP register status</th><th>Registered entry</th></tr>"
        + "".join(rows) + "</table>"
        "<form method=\"post\" action=\"/settings/mcp-install\">"
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "<input type=\"submit\" value=\"Register\"></form>"
        "<p class=\"supporting\">Touches: <code>~/.claude.json</code> "
        "(Claude Code) or <code>~/.codex/config.toml</code> (Codex). "
        "No project is touched.</p>"
        "</div>"
    )



def _hooks_panel(engine: Engine, node_id: str | None = None) -> str:
    """Guard/hook install (project-scoped): the user picks a project
    (explicitly — that is the confirmation of which project the hooks
    target) and a harness, then clicks Install. The hooks/guard are
    installed into the project's repo directory only (Claude:
    <code>.claude/settings.json</code> and hooks; Codex:
    <code>.codex/config.toml</code> <code>[features]</code> and
    <code>.codex/hooks.json</code>). The guard is project-scoped only,
    never global. The repo location is per (project_id, node_id): the
    install targets the repo THIS node holds for the project."""
    projects = engine.fetchall(
        """SELECT p.project_id, p.name, pl.repo FROM projects p
           LEFT JOIN project_locations pl
             ON pl.project_id = p.project_id AND pl.node_id = %s
           ORDER BY p.project_id""",
        (node_id,),
    )
    if not projects:
        return (
            '<div class="panel panel-project">'
            '<p><span class="scope-chip scope-chip-project">Project-scoped</span></p>'
            "<h2>Guard/hook install (project-scoped)</h2>"
            "<p>The hooks and guard are installed into the picked project's "
            "repo directory only. They only fire for that project — the "
            "guard is project-scoped only, never global.</p>"
            "<p>No projects registered yet — register one on the "
            "Register project tab first.</p>"
            "</div>"
        )
    options = "".join(
        f"<option value=\"{_escape(row['project_id'])}\">{_escape(row['project_id'])} — "
        f"{_escape(row.get('name') or '')} ({_escape(row.get('repo') or 'no repo dir')})</option>"
        for row in projects
    )
    return (
        '<div class="panel panel-project">'
        '<p><span class="scope-chip scope-chip-project">Project-scoped</span></p>'
        "<h2>Guard/hook install (project-scoped)</h2>"
        "<p>The hooks and guard are installed into the picked project's "
        "repo directory only. They only fire for that project — the "
        "guard is project-scoped only, never global.</p>"
        "<form method=\"post\" action=\"/settings/hooks-install\">"
        "Project <select name=\"project_id\">" + options + "</select> "
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "<input type=\"submit\" value=\"Install\"></form>"
        "<p class=\"supporting\">Touches: <code>.claude/settings.json</code> "
        "and hooks (Claude Code), or <code>.codex/config.toml</code> "
        "<code>[features]</code> and <code>.codex/hooks.json</code> (Codex). "
        "No global harness config is touched.</p>"
        "<p class=\"supporting\">Codex loads a project "
        "<code>.codex/config.toml</code> only for trusted projects — trust "
        "the project in Codex or the hooks are silently ignored.</p>"
        "</div>"
    )


def _helper_panel(engine: Engine, node_id: str | None = None) -> str:
    """Helper binding (human only): helper is human-declarable only — an
    agent cannot declare itself helper. The human binds a live session
    pid here (or via `workflow-app bind-helper`); the binding records the
    process start time, so pid reuse does not inherit the grant, and it
    is exempt from heartbeat freshness. Unbind revokes it; the session
    falls back to the plane default."""
    from workflow_app.roles import list_helper_bindings

    bindings = list_helper_bindings(engine)
    if bindings:
        rows = []
        for row in bindings:
            rows.append(
                f"<tr><td>{_escape(row.get('pid'))}</td>"
                f"<td>{_escape(row.get('harness') or '')}</td>"
                f"<td>{_escape(row.get('project_id') or '')}</td>"
                f"<td>{_escape(row.get('bound_by') or '—')}</td>"
                f"<td>{'live' if row.get('live') else 'dead'}</td>"
                "<td><form method=\"post\" action=\"/helper/unbind\">"
                f"<input type=\"hidden\" name=\"pid\" value=\"{_escape(row.get('pid'))}\">"
                f"<input type=\"hidden\" name=\"harness\" value=\"{_escape(row.get('harness') or '')}\">"
                "<input type=\"submit\" value=\"Unbind\"></form></td></tr>"
            )
        table = (
            "<table><tr><th>Pid</th><th>Harness</th><th>Project</th>"
            "<th>Bound by</th><th>Process</th><th></th></tr>"
            + "".join(rows) + "</table>"
        )
    else:
        table = "<p>No helper bindings.</p>"
    projects = engine.fetchall(
        "SELECT project_id, name FROM projects ORDER BY project_id", ()
    )
    options = "".join(
        f"<option value=\"{_escape(row['project_id'])}\">{_escape(row['project_id'])} — "
        f"{_escape(row.get('name') or '')}</option>"
        for row in projects
    )
    return (
        '<div class="panel panel-project">'
        '<p><span class="scope-chip scope-chip-project">Human only</span></p>'
        "<h2>Helper binding</h2>"
        "<p>Helper is human-declarable only: an agent cannot declare "
        "itself helper. Bind a live session pid here and the domain guard "
        "governs that session as helper (workflow files allowed, project "
        "files denied) until you unbind it. The binding names the process "
        "itself, so a reused pid does not inherit it.</p>"
        + table +
        "<form method=\"post\" action=\"/helper/bind\">"
        "Session pid <input type=\"text\" name=\"pid\"> "
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "Project <select name=\"project_id\">" + options + "</select> "
        "<input type=\"submit\" value=\"Bind as helper\"></form>"
        "<p class=\"supporting\">CLI form: <code>workflow-app bind-helper "
        "--pid &lt;pid&gt; --harness &lt;harness&gt; --project-id "
        "&lt;project-id&gt;</code>; revoke with <code>unbind-helper</code>.</p>"
        "</div>"
    )


def _projects_html(engine: Engine, node_id: str | None = None, tab: str = "register") -> str:
    """The Projects menu, three tabs: Register project (a board form
    calling the same init logic the CLI uses), Install guard/hook
    (the project-scoped hooks-install form), and Helper binding
    (human-only pid binding)."""
    def _tab(href: str, label: str, key: str) -> str:
        cls = ' class="active"' if key == tab else ""
        return f'<a href="{href}"{cls}>{label}</a>'
    tabs = (
        '<nav class="tabs">'
        + _tab("/projects?tab=register", "Register project", "register")
        + _tab("/projects?tab=hooks", "Install guard/hook", "hooks")
        + _tab("/projects?tab=helper", "Helper binding", "helper")
        + "</nav>"
    )
    if tab == "hooks":
        return tabs + _hooks_panel(engine, node_id)
    if tab == "helper":
        return tabs + _helper_panel(engine, node_id)
    node_note = (
        f"<p>This node: <code>{_escape(node_id)}</code></p>" if node_id
        else "<p class=\"warning\"><strong>This node is not registered</strong> — "
        "no node_id file in the run dir. Run "
        "<code>workflow-app install</code> first; registration refuses until then.</p>"
    )
    register = (
        '<div class="panel panel-project">'
        '<p><span class="scope-chip scope-chip-project">Project-scoped</span></p>'
        "<h2>Register project</h2>"
        "<p>Registers a project on this node: the project row (global), "
        "this node's repo location, and the guard/hooks served into the "
        "repo dir — the same init the CLI runs "
        "(<code>workflow-app init</code>). A project already registered "
        "on this node is refused.</p>"
        + node_note +
        "<form method=\"post\" action=\"/projects/register\">"
        "Project id <input type=\"text\" name=\"project_id\"> "
        "Repo path <input type=\"text\" name=\"repo_path\"> "
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "<input type=\"submit\" value=\"Register\"></form>"
        "<p class=\"supporting\">Touches: the projects and project_locations "
        "rows for this node, plus the repo dir's guard/hook files. "
        "No global harness config is touched.</p>"
        "</div>"
    )
    return tabs + _projects_list_html(engine, node_id) + register


def _general_info_html(engine: Engine, config: Config) -> str:
    """General info: this node's app version vs the DB's app_version,
    plus node_id, harness, and facts the app already knows.

    The version display is the operator's view of the MCP version gate:
    the MCP server refuses to serve when this node's version is lower
    than app_meta.app_version, so a mismatch reads here as a red banner,
    not a quiet row."""
    from workflow_app.mcp_server import _parse_version

    node_id = _this_node_id(config)
    row = engine.fetchone(
        "SELECT meta_value FROM app_meta WHERE meta_key = 'app_version'"
    )
    db_version = row["meta_value"] if row is not None else None
    node_row = (
        engine.fetchone(
            "SELECT app_version FROM nodes WHERE node_id = %s", (node_id,)
        ) if node_id is not None else None
    )
    node_version = config.app_version
    if db_version is None:
        banner = (
            "<p>The DB records no app_version yet — no update has run, "
            "so there is nothing to be behind.</p>"
        )
    elif _parse_version(node_version) < _parse_version(db_version):
        banner = (
            "<p class=\"version-bad\"><strong>Version mismatch:</strong> this node "
            f"runs {_escape(node_version)} but the DB records "
            f"{_escape(db_version)}. The MCP server refuses to serve until "
            "the app is updated to the DB version.</p>"
        )
    elif _parse_version(node_version) > _parse_version(db_version):
        banner = (
            "<p class=\"version-ok\">This node runs "
            f"{_escape(node_version)}, ahead of the DB's "
            f"{_escape(db_version)} — the MCP server serves.</p>"
        )
    else:
        banner = (
            "<p class=\"version-ok\">This node runs "
            f"{_escape(node_version)}, matching the DB — the MCP server serves.</p>"
        )
    facts = [
        ("Node id", f"<code>{_escape(node_id)}</code>" if node_id else
         "not registered — run <code>workflow-app install</code> first"),
        ("Harness", _escape(config.harness)),
        ("This node's app version", f"<code>{_escape(node_version)}</code>"),
        ("DB app_version (app_meta)", f"<code>{_escape(db_version)}</code>" if db_version else "not recorded"),
        ("Version recorded for this node (nodes)",
         f"<code>{_escape(node_row['app_version'])}</code>" if node_row is not None and node_row.get("app_version") else "—"),
        ("Board", f"<code>{_escape(config.board_host)}:{config.board_port}</code> (127.0.0.1 only)"),
        ("Run dir", f"<code>{_escape(config.run_dir)}</code>"),
    ]
    rows = "".join(
        f"<tr><th>{label}</th><td>{value}</td></tr>" for label, value in facts
    )
    return banner + f"<table>{rows}</table>"


def _setting_html(engine: Engine, config: Config, tab: str = "general") -> str:
    """The Setting menu, two tabs: General info (this node, versions)
    and Register MCP server (the global MCP registration form)."""
    def _tab(href: str, label: str, key: str) -> str:
        cls = ' class="active"' if key == tab else ""
        return f'<a href="{href}"{cls}>{label}</a>'
    tabs = (
        '<nav class="tabs">'
        + _tab("/settings?tab=general", "General info", "general")
        + _tab("/settings?tab=mcp", "Register MCP server", "mcp")
        + "</nav>"
    )
    if tab == "mcp":
        return tabs + _mcp_panel()
    return tabs + _general_info_html(engine, config)


def _status_html(engine: Engine) -> str:
    """Live counts: tasks by status, running agents, pending notices, HELD decisions."""
    by_status = engine.fetchall(
        "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status ORDER BY status"
    )
    agents = engine.fetchall(
        "SELECT role, COUNT(*) AS n FROM agents GROUP BY role ORDER BY role"
    )
    pending = engine.fetchone(
        "SELECT COUNT(*) AS n FROM notices WHERE is_pending"
    )
    held = engine.fetchone(
        "SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD'"
    )
    held_inbox = engine.fetchone(
        "SELECT COUNT(*) AS n FROM inbox WHERE status = 'HELD'"
    )
    parts = ["<h2>Tasks by status</h2><ul>" + "".join(
        f"<li>{_escape(row['status'])}: {row['n']}</li>" for row in by_status
    ) + "</ul>" if by_status else "<p>No tasks.</p>"]
    parts.append("<h2>Agents by role</h2><ul>" + "".join(
        f"<li>{_escape(row['role'])}: {row['n']}</li>" for row in agents
    ) + "</ul>" if agents else "<p>No agents registered.</p>")
    parts.append(
        f"<p>Pending notices: {pending['n']}. HELD decisions: {held['n']}. "
        f"HELD inbox entries: {held_inbox['n']}.</p>"
    )
    parts.append(
        "<p>Metrics (token / phase / gate) land with the metrics tool "
        "(Phase 6) — the metrics table is the store; nothing writes to it yet.</p>"
    )
    return "\n".join(parts)


class BoardHandler(BaseHTTPRequestHandler):
    """One request, one fresh engine connection, live from the DB."""

    config: Config = load_env_config()  # set by serve_board

    def log_message(self, *args: Any) -> None:  # keep the board quiet
        pass

    def _engine(self) -> Engine:
        return connect(self.config.db_dsn)

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        return {key: values[0] for key, values in parse_qs(raw).items() if values}

    def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's name
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        try:
            engine = self._engine()
        except Exception as exc:  # noqa: BLE001 — the DB is down: fail closed
            self._send(503, _page("App down", f"<p>The app is down (the DB is unreachable: {_escape(exc)}). No cached state is shown — workflow work is stalled until the app is back.</p>"))
            return
        try:
            if parsed.path == "/":
                self._send(200, _page("Dashboard", _dashboard_html(engine, query), active="dashboard"))
            elif parsed.path.startswith("/tasks/") and "/artifacts/" in parsed.path:
                task_id, _, artifact_id = parsed.path[len("/tasks/"):].partition("/artifacts/")
                status, body = _artifact_content_html(
                    engine, task_id.strip("/"), int(artifact_id.strip("/")),
                    _this_node_id(self.config))
                self._send(status, body.encode("utf-8"))
            elif parsed.path.startswith("/tasks/"):
                task_id = parsed.path[len("/tasks/"):].strip("/")
                status, body = _task_detail_html(
                    engine, task_id, _this_node_id(self.config))
                self._send(status, _page(f"Task {task_id}", body, active="dashboard"))
            elif parsed.path == "/decisions":
                self._redirect("/#gates")
            elif parsed.path == "/summary":
                self._redirect("/#summary")
            elif parsed.path == "/status":
                self._redirect("/#status")
            elif parsed.path == "/projects":
                tab = (query.get("tab") or ["register"])[0]
                tab = tab if tab in ("register", "hooks", "helper") else "register"
                self._send(200, _page("Projects", _projects_html(engine, _this_node_id(self.config), tab), active="projects"))
            elif parsed.path == "/projects/register":
                self._redirect("/projects?tab=register")
            elif parsed.path == "/settings":
                tab = (query.get("tab") or ["general"])[0]
                tab = tab if tab in ("general", "mcp") else "general"
                self._send(200, _page("Setting", _setting_html(engine, self.config, tab), active="setting"))
            else:
                self._send(404, _page("Not found", f"<p>No such page: {_escape(parsed.path)}</p>"))
        except Exception as exc:  # noqa: BLE001 — a failed read is not a page
            self._send(500, _page("Error", f"<p>The board failed to read the state: {_escape(exc)}</p>"))
        finally:
            engine.close()

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's name
        parsed = urlparse(self.path)
        form = self._read_form()
        try:
            engine = self._engine()
        except Exception as exc:  # noqa: BLE001 — the DB is down: fail closed
            self._send(503, _page("App down", f"<p>The app is down (the DB is unreachable: {_escape(exc)}). The Submit was not recorded.</p>"))
            return
        use_actor("human")
        try:
            if parsed.path == "/decisions":
                # The gate form Submit: fill + release in one step.
                task_id = form.get("task_id", "")
                gate = form.get("gate", "")
                verdict = form.get("verdict", "")
                decided_by = form.get("decided_by") or None
                expires_at = form.get("expires_at") or None
                fill_decision(engine, task_id, gate, verdict,
                              decided_by=decided_by, expires_at=expires_at,
                              release=True)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/decisions/") and parsed.path.endswith("/release"):
                decision_id = int(parsed.path.split("/")[2])
                release_decision(engine, decision_id)
                self._redirect("/decisions")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/park"):
                task_id = parsed.path.split("/")[2]
                park_task(engine, task_id, actor="human")
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/resume"):
                task_id = parsed.path.split("/")[2]
                resume_task(engine, task_id, actor="human")
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/slots"):
                task_id = parsed.path.split("/")[2]
                _submit_slots(engine, task_id, form)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/spawn"):
                task_id = parsed.path.split("/")[2]
                phase = form.get("phase", "")
                spawn_tool(engine, "worker", task_id, phase)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path == "/projects/register":
                # Register project: the board form for the CLI's init —
                # the same cmd_init, not a reimplementation. It reads the
                # install-generated node_id and refuses when the node is
                # not registered (no node_id file, or no nodes row).
                import argparse
                import contextlib
                import io

                from workflow_app.bootstrap import HARNESSES
                from workflow_app.cli import cmd_init

                project_id = form.get("project_id", "").strip()
                repo_path = form.get("repo_path", "").strip()
                harness = form.get("harness", "")
                if not project_id or not repo_path:
                    raise ValueError(
                        "project id and repo path are both required"
                    )
                if harness not in HARNESSES:
                    raise ValueError(
                        f"unknown harness {harness!r} (only claude and codex)"
                    )
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = cmd_init(argparse.Namespace(
                        name=project_id, location=repo_path, harness=harness))
                log = (out.getvalue() + err.getvalue()).strip()
                if rc != 0:
                    self._send(400, _page(
                        "Refused",
                        "<p>Project registration was refused:</p>"
                        f"<pre>{_escape(log)}</pre>"
                        "<p><a href=\"/projects?tab=register\">Back to Projects</a></p>",
                        active="projects"))
                else:
                    self._send(200, _page(
                        "Project registered",
                        f"<p>Project <strong>{_escape(project_id)}</strong> "
                        "registered on this node.</p>"
                        f"<pre>{_escape(log)}</pre>"
                        "<p><a href=\"/projects?tab=register\">Back to Projects</a></p>",
                        active="projects"))
            elif parsed.path == "/settings/mcp-install":
                # MCP registration only, global: the harness picks no
                # project — one workflow MCP server serves all projects.
                # No hook or guard file is touched here.
                from workflow_app.bootstrap import HARNESSES, register_mcp_global

                harness = form.get("harness", "")
                if harness not in HARNESSES:
                    raise ValueError(
                        f"unknown harness {harness!r} (only claude and codex)"
                    )
                mcp_note = register_mcp_global(harness)
                body = (
                    f"<p>Registered the MCP server <strong>globally</strong> "
                    f"for harness <strong>{_escape(harness)}</strong> "
                    f"({_escape(mcp_note)}). No project was touched — the "
                    f"hooks/guard are installed separately, per project.</p>"
                    "<p><a href=\"/settings?tab=mcp\">Back to Setting</a></p>"
                )
                self._send(200, _page("MCP registered", body, active="setting"))
            elif parsed.path == "/settings/hooks-install":
                # Guard/hook install only, project-scoped: the project
                # select IS the confirmation of which project the hooks
                # target. No MCP registration is done here.
                from workflow_app.bootstrap import (
                    HARNESSES,
                    install_static_resources,
                )

                project_id = form.get("project_id", "")
                harness = form.get("harness", "")
                if harness not in HARNESSES:
                    raise ValueError(
                        f"unknown harness {harness!r} (only claude and codex)"
                    )
                row = engine.fetchone(
                    """SELECT p.project_id, p.name, pl.repo FROM projects p
                       LEFT JOIN project_locations pl
                         ON pl.project_id = p.project_id AND pl.node_id = %s
                       WHERE p.project_id = %s""",
                    (_this_node_id(self.config), project_id),
                )
                if row is None:
                    raise ValueError(f"no such project: {project_id!r}")
                repo = row.get("repo") or ""
                if not repo or not Path(repo).is_dir():
                    raise ValueError(
                        f"project {project_id!r} has no repo directory on this "
                        f"machine (repo: {repo!r}) — record the repo for the project first, "
                        "or install by hand"
                    )
                installed = install_static_resources(harness, repo)
                body = (
                    f"<p>Installed the hooks/guard <strong>project-scoped</strong> "
                    f"for project <strong>{_escape(project_id)}</strong> "
                    f"({_escape(row.get('name') or '')}) into "
                    f"<code>{_escape(repo)}</code>. The guard only fires for "
                    f"this project — no global harness config was touched.</p><ul>"
                    + "".join(f"<li>{_escape(item)}</li>" for item in installed)
                    + "</ul><p><a href=\"/projects?tab=hooks\">Back to Projects</a></p>"
                )
                self._send(200, _page("Hooks installed", body, active="projects"))
            elif parsed.path == "/helper/bind":
                # Helper binding (human only): bind a live session pid.
                from workflow_app.roles import bind_helper

                pid = int(form.get("pid", ""))
                row = bind_helper(
                    engine, pid, form.get("harness", ""),
                    form.get("project_id", ""),
                    node_id=_this_node_id(self.config),
                )
                body = (
                    f"<p>Bound pid <strong>{pid}</strong> "
                    f"({_escape(row['agent_id'])}) as helper for project "
                    f"<strong>{_escape(row.get('project_id') or '')}</strong>.</p>"
                    "<p><a href=\"/projects?tab=helper\">Back to Helper binding</a></p>"
                )
                self._send(200, _page("Helper bound", body, active="projects"))
            elif parsed.path == "/helper/unbind":
                from workflow_app.roles import unbind_helper

                pid = int(form.get("pid", ""))
                result = unbind_helper(engine, pid, form.get("harness") or None)
                body = (
                    f"<p>Unbound pid <strong>{pid}</strong> "
                    f"({len(result['unbound'])} binding(s) revoked). The "
                    "session falls back to the plane default.</p>"
                    "<p><a href=\"/projects?tab=helper\">Back to Helper binding</a></p>"
                )
                self._send(200, _page("Helper unbound", body, active="projects"))
            else:
                self._send(404, _page("Not found", f"<p>No such action: {_escape(parsed.path)}</p>"))
        except Exception as exc:  # noqa: BLE001 — show the refusal, don't swallow it
            self._send(400, _page("Refused", f"<p>The action was refused: {_escape(exc)}</p>"))
        finally:
            engine.close()


def serve_board(config: Config | None = None, port: int | None = None) -> None:
    """Serve the board on 127.0.0.1 (the daemon's shape). Blocks."""
    cfg = config or load_env_config()
    BoardHandler.config = cfg
    server = ThreadingHTTPServer((cfg.board_host, port or cfg.board_port), BoardHandler)
    server.serve_forever()
