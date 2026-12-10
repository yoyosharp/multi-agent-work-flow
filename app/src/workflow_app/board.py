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
from workflow_app.db import Engine, connect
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


def _page(title: str, body: str) -> bytes:
    """One server-rendered page: left menu bar + content, no JS, no API calls."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>{_escape(title)} — workflow board</title>
<style>
body {{ font-family: sans-serif; margin: 1em 2em; }}
.layout {{ display: flex; gap: 2em; }}
.sidebar {{ width: 160px; flex-shrink: 0; }}
.sidebar a {{ display: block; margin-bottom: 0.5em; }}
main {{ flex: 1; min-width: 0; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid #999; padding: 0.3em 0.6em; text-align: left; }}
.warning {{ background: #fff3cd; border: 1px solid #cc9; padding: 0.5em; }}
section {{ margin-bottom: 1.5em; }}
</style></head>
<body>
<div class="layout">
<nav class="sidebar"><a href="/">Tasks</a><a href="/decisions">Pending gates</a>
<a href="/summary">Summary</a><a href="/status">Status</a>
<a href="/settings">Settings</a></nav>
<main>
<h1>{_escape(title)}</h1>
{body}
</main>
</div>
</body>
</html>""".encode("utf-8")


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
    return engine.fetchall(
        """SELECT agent_id, task_id, last_heartbeat FROM agents
           WHERE role = 'worker' AND last_heartbeat IS NOT NULL
           AND last_heartbeat > now() - (%s || ' minutes')::interval
           ORDER BY last_heartbeat DESC""",
        (str(stale_after),),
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


def _task_list_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """The task list: all loaded, paginated, with filter; living workers shown."""
    status = (query.get("status") or [None])[0]
    form_id = (query.get("form_id") or [None])[0]
    project_id = (query.get("project_id") or [None])[0]
    try:
        page = max(1, int((query.get("page") or ["1"])[0]))
    except ValueError:
        page = 1
    try:
        per_page = min(MAX_PER_PAGE, max(1, int((query.get("per_page") or [str(DEFAULT_PER_PAGE)])[0])))
    except ValueError:
        per_page = DEFAULT_PER_PAGE
    where = ["1 = 1"]
    params: list[Any] = []
    if status is not None:
        where.append("status = %s")
        params.append(status)
    if form_id is not None:
        where.append("form_id = %s")
        params.append(form_id)
    if project_id is not None:
        where.append("project_id = %s")
        params.append(project_id)
    tasks = engine.fetchall(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal
           FROM tasks
           WHERE """ + " AND ".join(where) + """
           ORDER BY created_at DESC""",
        params,
    )
    total = len(tasks)
    shown = tasks[(page - 1) * per_page: page * per_page]
    parts = [_migration_warning(engine)]
    parts.append(
        "<form method=\"get\">"
        "Status <input name=\"status\" value=\"" + _escape(status or "") + "\"> "
        "Form <input name=\"form_id\" value=\"" + _escape(form_id or "") + "\"> "
        "Project <input name=\"project_id\" value=\"" + _escape(project_id or "") + "\"> "
        "<input type=\"submit\" value=\"Filter\"></form>"
    )
    parts.append(f"<p>{total} task(s), page {page} (showing {len(shown)}).</p>")
    parts.append(
        "<table><tr><th>Task</th><th>Status</th><th>Phase</th>"
        "<th>Form</th><th>Goal</th></tr>"
    )
    for task in shown:
        parts.append(
            f"<tr><td><a href=\"/tasks/{_escape(task['task_id'])}\">"
            f"{_escape(task['task_id'])}</a></td>"
            f"<td>{_escape(task['status'])}</td><td>{_escape(task['phase'])}</td>"
            f"<td>{_escape(task['form_id'])} v{task['form_version']}</td>"
            f"<td>{_escape(task['goal'] or '')}</td></tr>"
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
    """The form's phases with the current one marked (the 14-step stepper)."""
    form = engine.fetchone(
        "SELECT phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if form is None:
        return "<p>Unknown form.</p>"
    items = []
    for entry in form.get("phases") or []:
        name = entry.get("phase")
        mark = " <strong>(current)</strong>" if name == task["phase"] else ""
        items.append(f"<li>{_escape(name)} — {_escape(entry.get('status') or '')}{mark}</li>")
    return "<ol>" + "".join(items) + "</ol>"


def _task_detail_html(engine: Engine, task_id: str) -> tuple[int, str]:
    """The task detail page (lazy-loaded: a separate page, not pre-rendered)."""
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                  created_at, updated_at FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        return 404, f"<p>No such task: {_escape(task_id)}</p>"
    parts = [
        f"<p><strong>Status:</strong> {_escape(task['status'])} — "
        f"<strong>Phase:</strong> {_escape(task['phase'])} — "
        f"<strong>Form:</strong> {_escape(task['form_id'])} v{task['form_version']} — "
        f"<strong>Project:</strong> {_escape(task['project_id'])}</p>",
        f"<p><strong>Goal:</strong> {_escape(task.get('goal') or '')}</p>",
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
            + (f", expires {_escape(row['expires_at'])}" if row.get("expires_at") else "")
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
    # The gate form for the current phase's human-decision gate (if any).
    form = engine.fetchone(
        "SELECT gates, phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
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
    # Spawn button (the human spawns a worker for the task's current phase).
    parts.append(
        "<h2>Spawn</h2>"
        "<form method=\"post\" action=\"/tasks/" + _escape(task_id) + "/spawn\">"
        f"<input type=\"hidden\" name=\"phase\" value=\"{_escape(task['phase'])}\">"
        "<input type=\"submit\" value=\"Spawn a worker for this phase\"></form>"
    )
    # Related files, folded by default (<details> — the server-side
    # rendering of "folded, opened as a modal by button"; no evidence /
    # test-result display, by the design).
    artifacts = engine.fetchall(
        """SELECT name, phase, kind, content_ref FROM artifacts WHERE task_id = %s
           ORDER BY artifact_id""",
        (task_id,),
    )
    parts.append("<details><summary>Artifacts (related files)</summary>")
    if artifacts:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(row['name'])} — phase {_escape(row['phase'] or '')} "
            f"({_escape(row['kind'] or '')})</li>"
            for row in artifacts
        ) + "</ul>")
    else:
        parts.append("<p>No artifacts recorded.</p>")
    parts.append("</details>")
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
            f"<li>{_escape(row['created_at'])} — {_escape(row['action'])} "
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


def _settings_html(engine: Engine) -> str:
    """The settings page: the MCP registration function. The user picks a
    project (explicitly — that is the confirmation of which project the
    hooks target) and a harness (Claude Code or Codex only), then clicks
    Install. The install splits in two: the MCP server is registered
    GLOBALLY (once, in the harness's global config — one server serves
    all projects), and the hooks/guard are installed project-scoped into
    the project's repo directory only (Claude:
    <code>.claude/settings.json</code> and hooks; Codex:
    <code>.codex/config.toml</code> <code>[features]</code> and
    <code>.codex/hooks.json</code>)."""
    projects = engine.fetchall(
        "SELECT project_id, name, repo FROM projects ORDER BY project_id"
    )
    parts = [
        "<p>The MCP server is registered <strong>globally</strong> (once, in "
        "the harness's global config — Claude <code>~/.claude.json</code>, "
        "Codex <code>~/.codex/config.toml</code>). One server serves all "
        "projects. The hooks/guard are installed <strong>project-scoped</strong> "
        "into the picked project's repo directory only (Claude: "
        "<code>.claude/settings.json</code> and hooks; Codex: "
        "<code>.codex/config.toml</code> <code>[features]</code> and "
        "<code>.codex/hooks.json</code>).</p>"
        "<p>Codex loads a project <code>.codex/config.toml</code> only for "
        "trusted projects — trust the project in Codex or the hooks are "
        "silently ignored.</p>"
    ]
    if not projects:
        parts.append(
            "<p>No projects registered yet — run "
            "<code>workflow-app install</code> first.</p>"
        )
        return "\n".join(parts)
    options = "".join(
        f"<option value=\"{_escape(row['project_id'])}\">{_escape(row['project_id'])} — "
        f"{_escape(row.get('name') or '')} ({_escape(row.get('repo') or 'no repo dir')})</option>"
        for row in projects
    )
    parts.append(
        "<form method=\"post\" action=\"/settings/mcp-install\">"
        "Project <select name=\"project_id\">" + options + "</select> "
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "<input type=\"submit\" value=\"Install\"></form>"
    )
    return "\n".join(parts)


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
                self._send(200, _page("Tasks", _task_list_html(engine, query)))
            elif parsed.path.startswith("/tasks/"):
                task_id = parsed.path[len("/tasks/"):].strip("/")
                status, body = _task_detail_html(engine, task_id)
                self._send(status, _page(f"Task {task_id}", body))
            elif parsed.path == "/decisions":
                self._send(200, _page("Pending gates", _pending_gates_html(engine)))
            elif parsed.path == "/summary":
                self._send(200, _page("Control-plane summary", render_summary_html(compose_summary(engine))))
            elif parsed.path == "/status":
                self._send(200, _page("Status", _status_html(engine)))
            elif parsed.path == "/settings":
                self._send(200, _page("Settings", _settings_html(engine)))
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
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/spawn"):
                task_id = parsed.path.split("/")[2]
                phase = form.get("phase", "")
                spawn_tool(engine, "worker", task_id, phase)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path == "/settings/mcp-install":
                # The MCP registration function, split in two: the MCP
                # server is registered globally (once, in the harness's
                # global config), and the hooks/guard are installed
                # project-scoped into the picked project's repo dir. The
                # project select IS the confirmation of which project the
                # hooks target.
                from workflow_app.bootstrap import (
                    HARNESSES,
                    install_static_resources,
                    register_mcp_global,
                )

                project_id = form.get("project_id", "")
                harness = form.get("harness", "")
                if harness not in HARNESSES:
                    raise ValueError(
                        f"unknown harness {harness!r} (only claude and codex)"
                    )
                row = engine.fetchone(
                    "SELECT project_id, name, repo FROM projects WHERE project_id = %s",
                    (project_id,),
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
                mcp_note = register_mcp_global(harness)
                installed = install_static_resources(harness, repo)
                body = (
                    f"<p>Registered the MCP server <strong>globally</strong> "
                    f"for harness <strong>{_escape(harness)}</strong> "
                    f"({mcp_note}), and installed the hooks/guard "
                    f"project-scoped for project "
                    f"<strong>{_escape(project_id)}</strong> "
                    f"({_escape(row.get('name') or '')}) into "
                    f"<code>{_escape(repo)}</code>.</p><ul>"
                    + "".join(f"<li>{_escape(item)}</li>" for item in installed)
                    + "</ul><p><a href=\"/settings\">Back to Settings</a></p>"
                )
                self._send(200, _page("MCP installed", body))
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
