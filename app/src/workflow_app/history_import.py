"""The .history/ → DB import — one-time only (Layer 3 Q2, DECIDED in part).

What migrates is the workflow state: tasks, phases, claims, notices,
inbox, qa, review, worklog, decisions/gates, form registry, agent
registry, tokens, locks/claims. What stays local-only (never imported):
the plane's session/liveness (pid, harness), the per-harness domain-guard
hook adapter, the MCP registration + minimal boot instruction, harness
memory, the project code, and the daemon's process/scheduler. Live
sessions are NOT imported — workers re-register via register_agent after
the import, and the plane re-reads state before resuming claims or
transitions (the recovery path).

Input contract — the .history/ shapes this importer reads. Anything it
cannot parse is skipped and listed in the receipt (fail-closed); the
helper resolves skipped items by hand. Charter prose is NOT imported
(the v7 task row holds one goal sentence); it is preserved in the backup.

- ``TASK_LIST.md`` — headings ``### <date>-<slug> — <STATUS>``; body lines
  ``Goal: <one line>`` (required), ``Task type: fix`` / ``Parent task:
  <slug>`` / ``Finding: <Fn>`` (bugfix signal), ``Review order: <quoted
  order>`` (snippet-review signal), ``Gate: <gate> <verdict>``
  (human-decision gates already decided). Other body lines are ignored.
- ``<slug>/worklog.md`` — ``[<date> <time>] <agent>: <phase> — <entry>``
  (phase marker; the last marker is the task's current phase). A line
  without a phase marker is still imported as a worklog row.
- ``<slug>/workers.md`` — ``DECLARED <phase> <worker-id> tokens: <t1>, <t2>``.
- ``<slug>/qa.md`` — ``Q<n>: <question>`` / ``A<n>: <answer>``;
  ``Manual-test decision: <CAMPAIGN|WAIVE>``.
- ``<slug>/review.md`` — ``PASS <phase>`` / ``FAIL <phase>`` verdict lines;
  ``F<n>: <text> — <verdict>`` finding lines.
- ``<slug>/manual-testing.md`` — ``Verdict: <PASS|FAIL|WAIVED>``.
- ``<slug>/commits.md`` — ``impl: <sha>[, <sha>...]`` / ``TEST_: <sha>[, ...]``.
- ``<slug>/<artifact files>`` — any file whose name matches a document
  artifact in the task's form (brief-impl.md, plan.md, brief-review.md,
  ...). Files matching nothing are listed as unmatched, not imported.
- Top-level ``inbox.md`` — ``<STATUS> <sender> <recipient> <type>
  <task-slug> | <body>`` (body a JSON object, or plain text).
- Top-level ``_runner-notices.md`` — ``NOTICE <role> <type> <task-slug> |
  <body>``.
- NOT read: top-level ``qa.md``, ``review.md``, ``worklog.md``,
  ``workers.md`` — their content lives in the per-task dirs. They are
  listed in the receipt as not-read, so the operator can confirm they are
  duplicates.

Mapping rules (the import restores state; it does not re-litigate v6):
- Form: ``Task type: fix`` or ``Parent task:`` → bugfix; ``Review
  order:`` → snippet-review; else feature. Both signals → ambiguous,
  the task is skipped. No Goal line → skipped.
- Phase: the last worklog phase marker (else the form's first phase). The
  phase must be in the form's phases and its declared status must equal
  the TASK_LIST status (decision #14); otherwise the task is skipped.
- Claims: a DECLARED row for a terminal task (DONE/DELIVERED/CANCEL) is
  RELEASED; a row for the task's current phase is EXECUTING (the live
  claim, already granted in v6 — the import restores the grant, and only
  new DECLAREs after the import go through ratify); any other row is
  RELEASED (its phase moved on).
- Decisions: every imported decision is RELEASED (it was acted on in v6).
  A manual-testing.md ``Verdict: PASS`` is recorded on the
  manual-test-question gate — the gate check accepts any non-refusal
  verdict, so it satisfies the manual-test gate and the manual-testing.md
  row artifact.
- Agents and locks are NOT imported (live sessions are local-only).
- The import runs in ONE transaction (all rows or none), writes the
  import receipt and one audit row in the same transaction, and refuses
  without a valid backup (backup-first, decision #6) or when a receipt
  already exists for the project (one-time only).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from workflow_app.audit import record_audit
from workflow_app.backup import read_manifest
from workflow_app.db import Engine

STATUSES = {"PLANNED", "IN_PROGRESS", "IN_REVIEW", "DONE", "DELIVERED", "CANCEL"}
TERMINAL_STATUSES = {"DONE", "DELIVERED", "CANCEL"}

# The v6 files the importer reads (top level) and the ones it does not.
TOP_LEVEL_READ = ("TASK_LIST.md", "inbox.md", "_runner-notices.md")
TOP_LEVEL_NOT_READ = ("qa.md", "review.md", "worklog.md", "workers.md")

HEADING_RE = re.compile(r"^### (\S+) — (\S+)\s*$")
GOAL_RE = re.compile(r"^Goal:\s+(.+)$")
TASK_TYPE_RE = re.compile(r"^Task type:\s+(.+)$")
PARENT_TASK_RE = re.compile(r"^Parent task:\s+(\S+)$")
FINDING_RE = re.compile(r"^Finding:\s+(\S+)$")
REVIEW_ORDER_RE = re.compile(r"^Review order:\s+(.+)$")
GATE_LINE_RE = re.compile(r"^Gate:\s+(\S+)\s+(\S+)\s*$")
WORKLOG_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})\] ([^:]+): (?:(\S+) — )?(.*)$"
)
DECLARED_RE = re.compile(r"^DECLARED (\S+) (\S+) tokens:(.*)$")
QUESTION_RE = re.compile(r"^Q(\d+):\s+(.+)$")
ANSWER_RE = re.compile(r"^A(\d+):\s+(.+)$")
MANUAL_TEST_DECISION_RE = re.compile(r"^Manual-test decision:\s+(CAMPAIGN|WAIVE)\s*$")
VERDICT_LINE_RE = re.compile(r"^(PASS|FAIL) (\S+)\s*$")
FINDING_LINE_RE = re.compile(r"^F(\d+):\s+(.+?)\s+—\s+(\S+)\s*$")
MANUAL_VERDICT_RE = re.compile(r"^Verdict:\s+(PASS|FAIL|WAIVED)\s*$")
IMPL_COMMITS_RE = re.compile(r"^impl:\s*(.+)$")
TEST_COMMITS_RE = re.compile(r"^TEST_:\s*(.+)$")
INBOX_RE = re.compile(r"^(HELD|RELEASED|CONSUMED) (\S+) (\S+) (\S+) (\S+) \| (.*)$")
NOTICE_RE = re.compile(r"^NOTICE (\S+) (\S+) (\S+) \| (.*)$")


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _body_json(raw: str) -> dict[str, Any]:
    """An inbox/notice body: a JSON object, or plain text wrapped as one."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"text": raw.strip()}
    if isinstance(parsed, dict):
        return parsed
    return {"text": raw.strip()}


# ---------------------------------------------------------------------------
# Parsers (pure: no DB access, no writes)
# ---------------------------------------------------------------------------


def parse_task_list(text: str) -> list[dict[str, Any]]:
    """Parse TASK_LIST.md into task entries (heading + body lines)."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        match = HEADING_RE.match(line)
        if match:
            if current is not None:
                entries.append(current)
            current = {
                "task_id": match.group(1),
                "status": match.group(2),
                "goal": None,
                "task_type": None,
                "parent_task": None,
                "finding": None,
                "review_order": None,
                "gates": [],
            }
            continue
        if current is None:
            continue
        if (m := GOAL_RE.match(line)) is not None:
            current["goal"] = m.group(1).strip()
        elif (m := TASK_TYPE_RE.match(line)) is not None:
            current["task_type"] = m.group(1).strip()
        elif (m := PARENT_TASK_RE.match(line)) is not None:
            current["parent_task"] = m.group(1).strip()
        elif (m := FINDING_RE.match(line)) is not None:
            current["finding"] = m.group(1).strip()
        elif (m := REVIEW_ORDER_RE.match(line)) is not None:
            current["review_order"] = m.group(1).strip()
        elif (m := GATE_LINE_RE.match(line)) is not None:
            current["gates"].append({"gate": m.group(1), "verdict": m.group(2)})
        # Any other body line is charter prose: not imported, preserved in
        # the backup. It is not a skip — the entry is not prose-free.
    if current is not None:
        entries.append(current)
    return entries


def infer_form(entry: dict[str, Any]) -> tuple[str | None, str | None]:
    """Infer the task's form from its TASK_LIST entry.

    Returns (form_id, reason-for-skip-or-None). Both bugfix and
    snippet-review signals is ambiguous — the task is skipped, not guessed.
    """
    is_fix = entry.get("task_type") == "fix" or entry.get("parent_task") is not None
    is_review = entry.get("review_order") is not None
    if is_fix and is_review:
        return None, "ambiguous form signals (both fix and review-order)"
    if is_fix:
        return "bugfix", None
    if is_review:
        return "snippet-review", None
    return "feature", None


def parse_worklog(text: str) -> tuple[list[dict[str, Any]], str | None, list[str]]:
    """Parse worklog.md. Returns (entries, last phase marker, skipped lines)."""
    entries: list[dict[str, Any]] = []
    skipped: list[str] = []
    last_phase: str | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = WORKLOG_RE.match(line)
        if match is None:
            skipped.append(f"worklog.md:{lineno}: {line[:80]}")
            continue
        when = datetime.fromisoformat(f"{match.group(1)}T{match.group(2)}:00+00:00")
        phase = match.group(4)
        if phase is not None:
            last_phase = phase
        entries.append({
            "created_at": when,
            "agent_id": match.group(3).strip(),
            "phase": phase,
            "entry": match.group(5).strip(),
        })
    return entries, last_phase, skipped


def parse_workers(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse workers.md DECLARED rows. Returns (claims, skipped lines)."""
    claims: list[dict[str, Any]] = []
    skipped: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = DECLARED_RE.match(line)
        if match is None:
            skipped.append(f"workers.md:{lineno}: {line[:80]}")
            continue
        tokens = [t.strip() for t in match.group(3).split(",") if t.strip()]
        claims.append({
            "phase": match.group(1),
            "worker_id": match.group(2),
            "resource_tokens": tokens,
        })
    return claims, skipped


def parse_qa(text: str) -> tuple[list[dict[str, Any]], str | None, list[str]]:
    """Parse qa.md. Returns (qa rows, manual-test decision, skipped lines)."""
    questions: dict[int, dict[str, Any]] = {}
    skipped: list[str] = []
    manual_test: str | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        if (m := QUESTION_RE.match(line)) is not None:
            num = int(m.group(1))
            if num in questions:
                skipped.append(f"qa.md:{lineno}: duplicate Q{num}")
                continue
            questions[num] = {"question": m.group(2).strip(), "answer": None, "status": "OPEN"}
        elif (m := ANSWER_RE.match(line)) is not None:
            num = int(m.group(1))
            if num not in questions:
                skipped.append(f"qa.md:{lineno}: answer without question A{num}")
                continue
            questions[num]["answer"] = m.group(2).strip()
            questions[num]["status"] = "ANSWERED"
        elif (m := MANUAL_TEST_DECISION_RE.match(line)) is not None:
            manual_test = m.group(1)
        else:
            skipped.append(f"qa.md:{lineno}: {line[:80]}")
    rows = [questions[num] for num in sorted(questions)]
    return rows, manual_test, skipped


def parse_review(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse review.md. Returns (reviews rows, skipped lines).

    A verdict line opens a reviews row for the phase; finding lines
    accumulate into the most recent verdict row's findings (or the row
    for the task's current phase when no verdict line precedes them —
    the caller passes the phase in via ``current_phase`` on the row).
    """
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    current: dict[str, Any] | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        if (m := VERDICT_LINE_RE.match(line)) is not None:
            current = {
                "phase": m.group(2), "verdict": m.group(1),
                "reviewer": None, "findings": [],
            }
            rows.append(current)
        elif (m := FINDING_LINE_RE.match(line)) is not None:
            if current is None:
                current = {"phase": None, "verdict": None, "reviewer": None, "findings": []}
                rows.append(current)
            current["findings"].append({
                "finding": f"F{m.group(1)}",
                "text": m.group(2).strip(),
                "verdict": m.group(3),
            })
        else:
            skipped.append(f"review.md:{lineno}: {line[:80]}")
    return rows, skipped


def parse_manual_testing(text: str) -> str | None:
    """Parse manual-testing.md. Returns the verdict, or None."""
    for line in text.splitlines():
        match = MANUAL_VERDICT_RE.match(line)
        if match is not None:
            return match.group(1)
    return None


def parse_commits(text: str) -> dict[str, list[str]]:
    """Parse commits.md into {impl: [shas], TEST_: [shas]}."""
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        if (m := IMPL_COMMITS_RE.match(line)) is not None:
            out["impl"] = [s.strip() for s in m.group(1).split(",") if s.strip()]
        elif (m := TEST_COMMITS_RE.match(line)) is not None:
            out["TEST_"] = [s.strip() for s in m.group(1).split(",") if s.strip()]
    return out


def parse_inbox(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse the top-level inbox.md. Returns (rows, skipped lines)."""
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = INBOX_RE.match(line)
        if match is None:
            skipped.append(f"inbox.md:{lineno}: {line[:80]}")
            continue
        rows.append({
            "status": match.group(1), "sender": match.group(2),
            "recipient_role": match.group(3), "message_type": match.group(4),
            "task_id": match.group(5), "body": _body_json(match.group(6)),
        })
    return rows, skipped


def parse_notices(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse the top-level _runner-notices.md. Returns (rows, skipped lines)."""
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = NOTICE_RE.match(line)
        if match is None:
            skipped.append(f"_runner-notices.md:{lineno}: {line[:80]}")
            continue
        rows.append({
            "recipient_role": match.group(1), "notice_type": match.group(2),
            "task_id": match.group(3), "body": _body_json(match.group(4)),
        })
    return rows, skipped


# ---------------------------------------------------------------------------
# The import
# ---------------------------------------------------------------------------

ROW_ARTIFACT_TABLES = {"qa.md": "qa", "review.md": "reviews", "manual-testing.md": "decisions"}


def _load_form(engine: Engine, form_id: str) -> dict[str, Any]:
    """The task's recorded form — the seed row (form_version 0)."""
    row = engine.fetchone(
        """SELECT form_id, form_version, phases, gates, artifacts
           FROM forms WHERE form_id = %s AND form_version = 0""",
        (form_id,),
    )
    if row is None:
        raise ValueError(f"no such form in the registry: {form_id!r}")
    return row


def _phase_entry(form: dict[str, Any], phase: str) -> dict[str, Any] | None:
    for entry in form.get("phases") or []:
        if entry.get("phase") == phase:
            return entry
    return None


def _missing_artifacts(task: dict[str, Any], form: dict[str, Any],
                       present: dict[str, bool]) -> list[dict[str, str]]:
    """Required artifacts of the phases up to and including the current
    phase that are not present. ``present`` maps artifact name → bool,
    computed from the parsed model (qa/review/decisions rows and document
    files). A missing artifact does not block the import — the task is
    imported and the gap is listed in the receipt, so the plane can
    re-record it (the next transition refuses until it exists).
    """
    phases = form.get("phases") or []
    names = [entry.get("phase") for entry in phases]
    by_name = {art.get("name"): art for art in form.get("artifacts") or []}
    missing: list[dict[str, str]] = []
    if task["phase"] not in names:
        return missing
    for entry in phases[: names.index(task["phase"]) + 1]:
        for name in entry.get("artifacts") or []:
            art = by_name.get(name)
            if art is None or not art.get("required"):
                continue
            if not present.get(name, False):
                missing.append({"task_id": task["task_id"], "artifact": name,
                                "phase": entry.get("phase")})
    return missing


def import_history(engine: Engine, history_dir: Path, project_id: str,
                   backup_dir: Path) -> dict[str, Any]:
    """Import a .history/ directory into the DB, once, for one project.

    Refuses without a valid backup (backup-first) or when a receipt
    already exists for the project (one-time only). The import runs in
    one transaction: all rows or none, with the receipt and one audit row
    in the same transaction. Returns the report dict.
    """
    history_dir = Path(history_dir)
    backup_dir = Path(backup_dir)
    manifest = read_manifest(backup_dir)
    if not history_dir.is_dir():
        raise ValueError(f"no such .history/ directory: {history_dir}")
    task_list_path = history_dir / "TASK_LIST.md"
    if not task_list_path.is_file():
        raise ValueError(f"no TASK_LIST.md in {history_dir}")

    project = engine.fetchone(
        "SELECT project_id FROM projects WHERE project_id = %s", (project_id,)
    )
    if project is None:
        raise ValueError(
            f"no such project: {project_id!r} — run `init --project-id {project_id}` first"
        )
    existing = engine.fetchone(
        "SELECT receipt_id FROM import_receipts WHERE project_id = %s", (project_id,)
    )
    if existing is not None:
        raise ValueError(
            f"project {project_id!r} was already imported "
            f"(receipt {existing['receipt_id']}) — the import is one-time only; "
            "restore from the backup to re-import"
        )

    # --- Parse (pure: no DB writes yet) -----------------------------------
    entries = parse_task_list(task_list_path.read_text(encoding="utf-8"))
    tasks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    unmatched_files: list[dict[str, str]] = []
    workers_by_task: dict[str, list[str]] = {}

    counts: dict[str, int] = {
        "tasks": 0, "claims": 0, "decisions": 0, "reviews": 0, "qa": 0,
        "worklog": 0, "artifacts": 0, "inbox": 0, "notices": 0,
    }

    for entry in entries:
        task_id = entry["task_id"]
        if entry["status"] not in STATUSES:
            skipped.append({"task_id": task_id, "reason": f"unknown status {entry['status']!r}"})
            continue
        if entry["goal"] is None:
            skipped.append({"task_id": task_id, "reason": "no Goal line in the TASK_LIST entry"})
            continue
        try:
            created = datetime.fromisoformat(f"{task_id[:10]}T00:00:00+00:00")
        except ValueError:
            skipped.append({"task_id": task_id, "reason": "task id does not start with a date"})
            continue
        form_id, form_reason = infer_form(entry)
        if form_id is None:
            skipped.append({"task_id": task_id, "reason": form_reason or "form could not be inferred"})
            continue
        form = _load_form(engine, form_id)
        task_dir = history_dir / task_id

        worklog, last_phase, wl_skipped = ([], None, [])
        if (task_dir / "worklog.md").is_file():
            worklog, last_phase, wl_skipped = parse_worklog(
                (task_dir / "worklog.md").read_text(encoding="utf-8"))
        skipped.extend({"task_id": task_id, "reason": s} for s in wl_skipped)
        phase = last_phase or (form["phases"][0].get("phase") if form.get("phases") else None)
        if phase is None or _phase_entry(form, phase) is None:
            skipped.append({"task_id": task_id, "reason": f"phase {phase!r} is not in form {form_id!r}"})
            continue
        if _phase_entry(form, phase).get("status") != entry["status"]:
            skipped.append({
                "task_id": task_id,
                "reason": f"phase {phase!r} carries status "
                          f"{_phase_entry(form, phase).get('status')!r}, "
                          f"but TASK_LIST says {entry['status']!r}",
            })
            continue

        # Per-task files.
        claims, cl_skipped = ([], [])
        if (task_dir / "workers.md").is_file():
            claims, cl_skipped = parse_workers((task_dir / "workers.md").read_text(encoding="utf-8"))
        skipped.extend({"task_id": task_id, "reason": s} for s in cl_skipped)
        qa_rows, manual_test, qa_skipped = ([], None, [])
        if (task_dir / "qa.md").is_file():
            qa_rows, manual_test, qa_skipped = parse_qa((task_dir / "qa.md").read_text(encoding="utf-8"))
        skipped.extend({"task_id": task_id, "reason": s} for s in qa_skipped)
        review_rows, rv_skipped = ([], [])
        if (task_dir / "review.md").is_file():
            review_rows, rv_skipped = parse_review((task_dir / "review.md").read_text(encoding="utf-8"))
        skipped.extend({"task_id": task_id, "reason": s} for s in rv_skipped)
        manual_verdict = None
        if (task_dir / "manual-testing.md").is_file():
            manual_verdict = parse_manual_testing(
                (task_dir / "manual-testing.md").read_text(encoding="utf-8"))
        commits: dict[str, list[str]] = {}
        if (task_dir / "commits.md").is_file():
            commits = parse_commits((task_dir / "commits.md").read_text(encoding="utf-8"))

        # Claims: the live claim restores as EXECUTING (already granted in
        # v6); anything else is RELEASED (its phase moved on, or the task
        # is terminal). A row for an unknown phase is skipped, not guessed.
        claim_rows = []
        for claim in claims:
            if _phase_entry(form, claim["phase"]) is None:
                skipped.append({
                    "task_id": task_id,
                    "reason": f"workers.md row for unknown phase {claim['phase']!r}",
                })
                continue
            if entry["status"] in TERMINAL_STATUSES:
                status = "RELEASED"
            elif claim["phase"] == phase:
                status = "EXECUTING"
            else:
                status = "RELEASED"
            claim_rows.append({**claim, "status": status})
        workers_by_task[task_id] = [c["worker_id"] for c in claim_rows]

        # Decisions: every imported decision was acted on in v6 → RELEASED.
        decision_rows = [
            {"gate": g["gate"], "verdict": g["verdict"], "decided_by": "human", "status": "RELEASED"}
            for g in entry["gates"]
        ]
        if manual_test is not None:
            decision_rows.append({
                "gate": "manual-test-question", "verdict": manual_test,
                "decided_by": "human", "status": "RELEASED",
            })
        if manual_verdict is not None:
            decision_rows.append({
                "gate": "manual-test-question",
                "verdict": {"WAIVED": "WAIVE"}.get(manual_verdict, manual_verdict),
                "decided_by": "human", "status": "RELEASED",
            })

        # Reviews: the reviewer is the DECLARED worker for the phase when
        # known, else "imported". Findings without a verdict line land on
        # the task's current phase.
        for row in review_rows:
            if row["phase"] is None:
                row["phase"] = phase
            if row["reviewer"] is None:
                row["reviewer"] = next(
                    (c["worker_id"] for c in claim_rows if c["phase"] == row["phase"]),
                    "imported",
                )

        # Document artifacts: files in the task dir whose name matches a
        # document artifact in the form. Anything else is unmatched.
        artifacts_by_name = {
            art.get("name"): art for art in form.get("artifacts") or []
            if art.get("kind") == "document"
        }
        artifact_rows: list[dict[str, Any]] = []
        if task_dir.is_dir():
            for path in sorted(task_dir.iterdir()):
                if not path.is_file() or path.name in (
                    "worklog.md", "workers.md", "qa.md", "review.md",
                    "manual-testing.md", "commits.md",
                ):
                    continue
                art = artifacts_by_name.get(path.name)
                if art is None:
                    unmatched_files.append({"task_id": task_id, "file": path.name})
                    continue
                artifact_rows.append({
                    "name": path.name, "phase": art.get("phase"),
                    "kind": "document", "required": bool(art.get("required")),
                    "content_ref": f"{task_id}/{path.name}",
                })
        for name, shas in commits.items():
            artifact_name = "impl-commits" if name == "impl" else "TEST_-commits"
            art = artifacts_by_name.get(artifact_name)
            if art is None:
                unmatched_files.append({"task_id": task_id, "file": "commits.md"})
                continue
            artifact_rows.append({
                "name": artifact_name, "phase": art.get("phase"),
                "kind": "document", "required": bool(art.get("required")),
                "content_ref": json.dumps(shas),
            })

        # What is present (for the missing-artifact check): row artifacts
        # from the parsed rows, document artifacts from the files.
        present: dict[str, bool] = {}
        for name, table in ROW_ARTIFACT_TABLES.items():
            if table == "qa":
                present[name] = bool(qa_rows)
            elif table == "reviews":
                present[name] = bool(review_rows)
            elif table == "decisions":
                present[name] = any(
                    d["gate"] == "manual-test-question" or d["verdict"] in ("PASS", "WAIVE")
                    for d in decision_rows
                ) and any(d["status"] in ("RELEASED", "CONSUMED") for d in decision_rows)
        for row in artifact_rows:
            present[row["name"]] = True
        task = {
            "task_id": task_id, "project_id": project_id, "form_id": form_id,
            "form_version": 0, "status": entry["status"], "phase": phase,
            "goal": entry["goal"], "created_at": created,
            "claims": claim_rows, "decisions": decision_rows,
            "reviews": review_rows, "qa": qa_rows, "worklog": worklog,
            "artifacts": artifact_rows,
        }
        missing.extend(_missing_artifacts(task, form, present))
        tasks.append(task)

    # Top-level coordination files (rows carry their task id).
    inbox_rows, inbox_skipped = ([], [])
    if (history_dir / "inbox.md").is_file():
        inbox_rows, inbox_skipped = parse_inbox((history_dir / "inbox.md").read_text(encoding="utf-8"))
    skipped.extend({"task_id": "", "reason": s} for s in inbox_skipped)
    notice_rows, notice_skipped = ([], [])
    if (history_dir / "_runner-notices.md").is_file():
        notice_rows, notice_skipped = parse_notices(
            (history_dir / "_runner-notices.md").read_text(encoding="utf-8"))
    skipped.extend({"task_id": "", "reason": s} for s in notice_skipped)
    imported_ids = {t["task_id"] for t in tasks}
    inbox_rows = [r for r in inbox_rows if r["task_id"] in imported_ids] or inbox_rows
    kept_inbox = []
    for row in inbox_rows:
        if row["task_id"] not in imported_ids:
            skipped.append({"task_id": row["task_id"], "reason": "inbox row for a task that was not imported"})
            continue
        kept_inbox.append(row)
    kept_notices = []
    for row in notice_rows:
        if row["task_id"] not in imported_ids:
            skipped.append({"task_id": row["task_id"], "reason": "notice row for a task that was not imported"})
            continue
        kept_notices.append(row)

    counts = {
        "tasks": len(tasks),
        "claims": sum(len(t["claims"]) for t in tasks),
        "decisions": sum(len(t["decisions"]) for t in tasks),
        "reviews": sum(len(t["reviews"]) for t in tasks),
        "qa": sum(len(t["qa"]) for t in tasks),
        "worklog": sum(len(t["worklog"]) for t in tasks),
        "artifacts": sum(len(t["artifacts"]) for t in tasks),
        "inbox": len(kept_inbox),
        "notices": len(kept_notices),
    }

    # --- Insert (one transaction: all rows or none) -----------------------
    manifest_sha = _file_sha256(backup_dir / "manifest.json")
    with engine.transaction():
        for task in tasks:
            engine.execute(
                """INSERT INTO tasks
                   (task_id, project_id, form_id, form_version, status, phase, goal, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (task["task_id"], task["project_id"], task["form_id"], task["form_version"],
                 task["status"], task["phase"], task["goal"], task["created_at"]),
            )
            for claim in task["claims"]:
                engine.execute(
                    """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status)
                       VALUES (%s, %s, %s, %s::jsonb, %s)""",
                    (task["task_id"], claim["worker_id"], claim["phase"],
                     json.dumps(claim["resource_tokens"]), claim["status"]),
                )
            for decision in task["decisions"]:
                engine.execute(
                    """INSERT INTO decisions (task_id, gate, verdict, decided_by, status)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (task["task_id"], decision["gate"], decision["verdict"],
                     decision["decided_by"], decision["status"]),
                )
            for review in task["reviews"]:
                engine.execute(
                    """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings)
                       VALUES (%s, %s, %s, %s, %s::jsonb)""",
                    (task["task_id"], review["phase"], review["reviewer"],
                     review["verdict"], json.dumps(review["findings"])),
                )
            for qa in task["qa"]:
                engine.execute(
                    """INSERT INTO qa (task_id, question, answer, status)
                       VALUES (%s, %s, %s, %s)""",
                    (task["task_id"], qa["question"], qa["answer"], qa["status"]),
                )
            for entry in task["worklog"]:
                engine.execute(
                    """INSERT INTO worklog (task_id, agent_id, entry, created_at)
                       VALUES (%s, %s, %s, %s)""",
                    (task["task_id"], entry["agent_id"], entry["entry"], entry["created_at"]),
                )
            for artifact in task["artifacts"]:
                engine.execute(
                    """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (task["task_id"], artifact["name"], artifact["phase"],
                     artifact["kind"], artifact["required"], artifact["content_ref"]),
                )
        for row in kept_inbox:
            engine.execute(
                """INSERT INTO inbox (task_id, sender, recipient_role, message_type, body, status)
                   VALUES (%s, %s, %s, %s, %s::jsonb, %s)""",
                (row["task_id"], row["sender"], row["recipient_role"], row["message_type"],
                 json.dumps(row["body"]), row["status"]),
            )
        for row in kept_notices:
            engine.execute(
                """INSERT INTO notices (task_id, recipient_role, notice_type, body, is_pending)
                   VALUES (%s, %s, %s, %s::jsonb, true)""",
                (row["task_id"], row["recipient_role"], row["notice_type"], json.dumps(row["body"])),
            )
        receipt = engine.fetchone(
            """INSERT INTO import_receipts
               (project_id, history_path, backup_path, backup_manifest_sha,
                counts, skipped, missing, unmatched_files, status)
               VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, 'completed')
               RETURNING receipt_id""",
            (project_id, str(history_dir), str(backup_dir), manifest_sha,
             json.dumps(counts), json.dumps(skipped), json.dumps(missing),
             json.dumps(unmatched_files)),
        )
        record_audit(engine, "import", project_id, "history-import", "import-history")

    return {
        "imported": True,
        "project_id": project_id,
        "history_path": str(history_dir),
        "backup_path": str(backup_dir),
        "receipt_id": receipt["receipt_id"],
        "counts": counts,
        "skipped": skipped,
        "missing": missing,
        "unmatched_files": unmatched_files,
        "workers": sorted({w for ws in workers_by_task.values() for w in ws}),
        "not_read": list(TOP_LEVEL_NOT_READ),
    }
