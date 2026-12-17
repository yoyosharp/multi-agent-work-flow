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

Input contract — the .history/ shapes this importer reads. The REAL
dialect (the live history, audited 2026-12-09 in
``workspace/user/files/v7-import-dialect-samples.md``) is primary; the
OLD dialect (the synthetic fixture's shapes, used by the Phase 9 fixture)
is still accepted, so an older history imports too. Anything the importer
cannot parse is skipped and listed in the receipt (fail-closed); the
helper resolves skipped items by hand. Charter prose is NOT imported
(the v7 task row holds one goal sentence); it is preserved in the backup.

- ``TASK_LIST.md`` — headings ``### <date>-<slug> — <STATUS>`` in five
  styles: bare (``— DELIVERED``), annotated bold
  (``— **DELIVERED 27-11 08:5x** (arc)``), annotated plain
  (``— DELIVERED (arc)``), ``— DONE (annotation)``, live
  (``— IN_REVIEW · **...** (arc)``). Status is the first token after
  ``— `` with ``**`` stripped; the trailing arc-prose is tolerated and
  captured as an annotation. Goal is ``- **Desc**: <one line>`` (fallback
  ``- **Scope**: ...`` for recent entries; the old ``Goal:`` line is
  still accepted). ``Task type:`` / ``Parent task:`` / ``Finding:`` /
  ``Review order:`` / ``Gate:`` lines are still read when present, but
  the real history has none of them — form inference no longer depends
  on them (see below).
- ``<slug>/worklog.md`` — real: ``**<date> ~<hh>:<mm>x +07 — ROLE:
  title.**`` (fuzzy minutes, ``x`` = redacted digit, replaced by 0 and
  noted) or ``- <date> ~<hh>:<mm>x +07 — <role>: <entry>``, followed by
  multiline paragraphs that belong to the entry. Old:
  ``[<date> <time>] <agent>: <phase> — <entry>`` (the phase marker is
  kept as a fallback phase source). A line without an entry start is
  still imported as a continuation of the current entry; a line with no
  current entry is skipped and listed.
- ``<slug>/workers.md`` — real: a pipe-table ledger with columns
  ``# | Worker | Host:Pid | Launched-by | Phase | Write domain |
  Resource tokens | Claimed-at | Status | Granted-at | Notes``; the
  Status cell carries the claim's arc. Old: ``DECLARED <phase>
  <worker-id> tokens: <t1>, <t2>`` rows. The latest claim row (highest
  ``#``) is the phase source (see below).
- ``<slug>/qa.md`` — real: a pipe-table Q&A (``| Qn | Question |
  Answer | ... |``); the answer cell's content decides the status
  (CONSUMED/answered → ANSWERED, empty/none → OPEN). Old: ``Q<n>:
  <question>`` / ``A<n>: <answer>``; ``Manual-test decision:
  <CAMPAIGN|WAIVE>``.
- ``<slug>/review.md`` — real: a pipe-table of findings
  (``| Fn | Location | Severity | Text | Verdict |``) plus
  ``### Pass complete — Fn..Fm`` / ``— No findings`` (a PASS verdict
  row for the review phase). Old: ``PASS <phase>`` / ``FAIL <phase>``
  verdict lines; ``F<n>: <text> — <verdict>`` finding lines.
- ``<slug>/manual-testing.md`` — real: a verdict table
  (``| An | Assertion | Expected | Observed | Verdict |``) with
  PASS/FAIL cells; the verdict is the majority (a tie records no
  verdict). Old: ``Verdict: <PASS|FAIL|WAIVED>`` (still accepted and
  wins when present).
- ``<slug>/inbox.md`` (per task) — real: three row dialects plus a
  SHUTDOWN marker. Bracket-prose
  (``[YYYY-MM-DD ~HH:MMx +07 sender → recipient, tag] prose``),
  pipe-table (``| date | sender | message |``), dash-list
  (``- YYYY-MM-DD HH:MM +0700 — sender: prose …``), and
  ``SHUTDOWN — operator shutdown (at ...)``. The task id comes from the
  directory. Top-level ``inbox.md`` is still read when present (old
  ``<STATUS> <sender> <recipient> <type> <task-slug> | <body>`` rows).
- Top-level ``_runner-notices.md`` — real: chunked on notice heads
  (``- [ ] <ISO8601> role=<plane|worker:slug> kind=<diff|overdue|
  worker-wake> summary="..."``); one head is one notice row, and the
  body (``== <slug> CHANGED`` blocks, sha evidence lines, row echoes)
  is a structured payload, not per-line skip noise. Old: ``NOTICE
  <role> <type> <task-slug> | <body>`` lines.
- Commits are NOT imported (user decision, 2026-12-09): there is no
  ``commits.md`` in the real history (commits live in prose), and commit
  lists are not state — they live in the backup and the prose. A
  ``commits.md`` file in a task dir is ignored, not listed as unmatched.
  The form's ``impl-commits`` / ``TEST_-commits`` / ``fix-commits``
  artifacts are therefore listed as missing in the receipt for tasks
  past those phases. Remediation: when the task is resumed, the worker
  holding the claim on the task's current phase backfills the missing
  artifacts via submit_artifact (real SHAs; audited as backfill) —
  submit_artifact is worker-only, the plane cannot record them.
  Transition/ratify refuse until they exist.
- ``<slug>/<artifact files>`` — any file whose name matches a document
  artifact in the task's form (brief-impl.md, plan.md, brief-review.md,
  ...). Files matching nothing are listed as unmatched, not imported.
- NOT read: top-level ``qa.md``, ``review.md``, ``worklog.md``,
  ``workers.md`` — their content lives in the per-task dirs. They are
  listed in the receipt as not-read, so the operator can confirm they
  are duplicates.

Mapping rules (the import restores state; it does not re-litigate v6):
- Form (user decision, 2026-12-09): artifact census first —
  ``brief-review.md`` present in the task dir → snippet-review; then
  ``Desc:`` (or ``Scope:``) prose keywords for bugfix (the words
  fix/bug as standalone tokens, or a ``Related`` line pointing at a
  parent review task — a referenced task whose dir holds
  ``brief-review.md``); else feature. The old signals (``Task type:
  fix``, ``Parent task:``, ``Review order:``) still count when present.
  Both bugfix and snippet-review signals → ambiguous, the task is
  skipped.
- Phase (user decision, 2026-12-09): the workers table's latest claim
  row (parenthetical stripped, e.g. ``impl (diagnose + fix)`` →
  ``impl``; ``review`` → ``review-pass-1`` for snippet-review, ``test``
  → ``unit-test``). The phase is resolved against the form's order and
  the TASK_LIST status: if the latest claim's phase already carries the
  TASK_LIST status it is the current phase; otherwise the task has
  moved past it, and the current phase is the first later phase in the
  form's order carrying that status (so a DELIVERED task resolves to
  ``delivered`` and an IN_REVIEW review task to ``adjudication`` — the
  workers table records worked phases, never the terminal phase). The
  TASK_LIST ``**Status**`` line is a cross-check only (a contradiction
  is noted, never a skip). If no phase can be determined from the
  workers table, the worklog's last phase marker is tried, then the
  form's first phase. The resolved phase's declared status must equal
  the TASK_LIST status (decision #14); otherwise the task is skipped.
- Claims: a row for a terminal task (DONE/DELIVERED/CANCEL) is
  RELEASED; a row for the task's current phase is EXECUTING (the live
  claim, already granted in v6 — the import restores the grant, and only
  new DECLAREs after the import go through ratify); any other row is
  RELEASED (its phase moved on).
- Decisions: every imported decision is RELEASED (it was acted on in v6).
  A manual-testing.md verdict is recorded on the manual-test-question
  gate — the gate check accepts any non-refusal verdict, so it satisfies
  the manual-test gate and the manual-testing.md row artifact.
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
from pathlib import Path
from typing import Any

from workflow_app.audit import record_audit
from workflow_app.backup import read_manifest
from workflow_app.db import Engine, iso_to_epoch, now_epoch, parse_json_fields, use_actor

STATUSES = {"PLANNED", "IN_PROGRESS", "IN_REVIEW", "DONE", "DELIVERED", "CANCEL"}
TERMINAL_STATUSES = {"DONE", "DELIVERED", "CANCEL"}

# The v6 files the importer reads (top level) and the ones it does not.
TOP_LEVEL_READ = ("TASK_LIST.md", "inbox.md", "_runner-notices.md")
TOP_LEVEL_NOT_READ = ("qa.md", "review.md", "worklog.md", "workers.md")

# TASK_LIST headings: ### <date>-<slug> — <rest>; the status is the first
# token of <rest> with ** stripped (five styles, S1–S5).
HEADING_RE = re.compile(r"^### (\S+) — (.+?)\s*$")
GOAL_RE = re.compile(r"^Goal:\s+(.+)$")
DESC_RE = re.compile(r"^-\s+\*\*Desc\*\*:\s*(.+)$")
SCOPE_RE = re.compile(r"^-\s+\*\*Scope\*\*:\s*(.+)$")
RELATED_RE = re.compile(r"^-\s+\*\*Related\*\*:\s*(.+)$")
STATUS_LINE_RE = re.compile(r"^-\s+\*\*Status\*\*:\s*(.+)$")
TASK_TYPE_RE = re.compile(r"^Task type:\s+(.+)$")
PARENT_TASK_RE = re.compile(r"^Parent task:\s+(\S+)$")
FINDING_RE = re.compile(r"^Finding:\s+(\S+)$")
REVIEW_ORDER_RE = re.compile(r"^Review order:\s+(.+)$")
GATE_LINE_RE = re.compile(r"^Gate:\s+(\S+)\s+(\S+)\s*$")
# worklog: old [date time] marker; real bold and dash entries (fuzzy minutes).
WORKLOG_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})\] ([^:]+): (?:(\S+) — )?(.*)$"
)
BOLD_WORKLOG_RE = re.compile(
    r"^\*\*(\d{4}-\d{2}-\d{2})\s+~?(\d{2}):(\d)([0-9x])\s+\+07\s+—\s+([^:]+):\s+(.*)$"
)
DASH_WORKLOG_RE = re.compile(
    r"^-\s+(\d{4}-\d{2}-\d{2})\s+~?(\d{2}):(\d)([0-9x])\s+\+07\s+—\s+([^:]+):\s+(.*)$"
)
# workers: old DECLARED rows; real pipe-table ledger.
DECLARED_RE = re.compile(r"^DECLARED (\S+) (\S+) tokens:(.*)$")
# qa: old Qn:/An: lines.
QUESTION_RE = re.compile(r"^Q(\d+):\s+(.+)$")
ANSWER_RE = re.compile(r"^A(\d+):\s+(.+)$")
MANUAL_TEST_DECISION_RE = re.compile(r"^Manual-test decision:\s+(CAMPAIGN|WAIVE)\s*$")
# review: old PASS/FAIL + F<n>: lines; real ### Pass complete.
VERDICT_LINE_RE = re.compile(r"^(PASS|FAIL) (\S+)\s*$")
FINDING_LINE_RE = re.compile(r"^F(\d+):\s+(.+?)\s+—\s+(\S+)\s*$")
PASS_COMPLETE_RE = re.compile(r"^#{1,3}\s+Pass complete\b(.*)$")
# manual-testing: old Verdict: line.
MANUAL_VERDICT_RE = re.compile(r"^Verdict:\s+(PASS|FAIL|WAIVED)\s*$")
# inbox: old top-level rows.
INBOX_RE = re.compile(r"^(HELD|RELEASED|CONSUMED) (\S+) (\S+) (\S+) (\S+) \| (.*)$")
# inbox: real per-task dialects.
BRACKET_INBOX_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2})\s+~?(\d{2}):(\d)([0-9x])\s*\+07\s+"
    r"(.+?)\s+→\s+([^\],]+?)(?:\s*,\s*([^\]]+))?\]\s*(.*)$"
)
DASH_INBOX_RE = re.compile(
    r"^-\s+(\d{4}-\d{2}-\d{2})\s+\S+\s+\+0700\s+—\s+([^:]+):\s+(.*)$"
)
SHUTDOWN_RE = re.compile(r"^SHUTDOWN\s+—\s+(.*)$")
# notices: old NOTICE lines; real chunked heads + body lines.
NOTICE_RE = re.compile(r"^NOTICE (\S+) (\S+) (\S+) \| (.*)$")
NOTICE_HEAD_RE = re.compile(
    r"^-\s+\[( |x)\]\s+(\S+)\s+role=(\S+)\s+kind=(\S+)\s+summary=\"([^\"]*)\"\s*$"
)
NOTICE_CHANGED_RE = re.compile(r"^\s+==\s+(\S+)\s+CHANGED\s*$")
NOTICE_SHA_RE = re.compile(r"^\s+([0-9a-f]{64})\s+(\S+)\s*$")
NOTICE_ROW_RE = re.compile(r"^\s+row\s+(\d+)\s+\[([^\]]+)\]\s+(\S+)\s+—\s+(.*)$")

# Bugfix keywords in a Desc:/Scope: line, as standalone tokens (a token
# may carry hyphens/underscores, so "userlog-fix" is one token and does
# NOT match — it is a slug reference, not the word "fix").
BUGFIX_TOKENS = {"fix", "bug", "bugfix", "fixes", "bugs"}
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_TASK_SLUG_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*\b")

# Workers-table phase labels that are not form phases, and what they mean.
WORKERS_PHASE_ALIASES = {"review": "review-pass-1", "test": "unit-test"}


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


def _pipe_cells(line: str) -> list[str]:
    """Split a pipe-table line into cells (leading/trailing pipes dropped)."""
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_pipe_separator(cells: list[str]) -> bool:
    """A ``|---|---|`` separator row (cells of dashes, optionally coloned)."""
    return bool(cells) and all(
        re.fullmatch(r":?-{2,}:?", cell) is not None for cell in cells if cell != ""
    )


# Column labels of a pipe-table header row. The real tables mostly have NO
# header row (the first row is data), so a row is a header only when one of
# its cells is exactly one of these labels — a data cell never is (a worker
# cell may CONTAIN "worker", but it is never exactly "worker").
PIPE_HEADER_LABELS = {
    "#", "q", "f", "an", "no", "id", "n",
    "worker", "host:pid", "launched-by", "phase", "write domain",
    "resource tokens", "claimed-at", "status", "granted-at", "notes",
    "question", "answer", "finding", "verdict", "severity", "resolution",
    "assertion", "expected", "observed", "message", "sender", "date",
    "evidence", "file", "line", "description",
}


def _is_pipe_header(cells: list[str]) -> bool:
    """True when a pipe row is a header row (one of its cells is exactly a
    known column label). Data rows are never headers."""
    return any(cell.strip().lower() in PIPE_HEADER_LABELS for cell in cells)


def _find_col(header: list[str] | None, names: list[str], default: int | None) -> int | None:
    """The index of the first header cell containing any of ``names``
    (case-insensitive substring), else ``default``. With no header (the
    real tables mostly have none) the positional default applies."""
    if header is None:
        return default
    lowered = [cell.lower() for cell in header]
    for i, cell in enumerate(lowered):
        if any(name in cell for name in names):
            return i
    return default


def _fuzzy_minutes(tens: str, ones: str) -> tuple[int, bool]:
    """Minutes from a real-dialect time's ``<tens><ones|x>`` pair. An ``x``
    (redacted digit) becomes 0 — the closest readable time — and the
    caller notes it."""
    if ones == "x":
        return int(tens) * 10, True
    return int(tens) * 10 + int(ones), False


def _strip_phase_paren(label: str) -> str:
    """A workers-table Phase label with its trailing parenthetical removed
    (``impl (diagnose + fix)`` → ``impl``)."""
    return re.sub(r"\s*\(.*\)\s*$", "", label.strip()).strip()


def _normalize_workers_phase(label: str | None, form_id: str,
                             form_phases: list[str]) -> str | None:
    """Map a workers-table Phase label to a phase of the form, or None.
    Exact match first, then the known aliases (``review`` →
    ``review-pass-1`` for snippet-review, ``test`` → ``unit-test``)."""
    if label is None:
        return None
    stripped = _strip_phase_paren(label)
    if stripped in form_phases:
        return stripped
    alias = WORKERS_PHASE_ALIASES.get(stripped.lower())
    if alias is not None and alias in form_phases:
        return alias
    return None


def _desc_has_fix_bug(text: str | None) -> bool:
    """True when a Desc:/Scope: line carries a bugfix keyword as a
    standalone token (``fix`` / ``bug`` / ``bugfix`` / ``fixes`` /
    ``bugs``). Hyphenated slugs (``userlog-fix``) are single tokens and
    do not match."""
    if not text:
        return False
    return any(
        token.lower() in BUGFIX_TOKENS
        for token in _TOKEN_RE.findall(text)
    )


def _related_to_review_task(entry: dict[str, Any], history_dir: Path) -> bool:
    """True when the entry's ``Related`` line points at a parent review
    task — a referenced task slug whose directory holds
    ``brief-review.md`` (the snippet-review charter)."""
    related = entry.get("related") or ""
    for slug in _TASK_SLUG_RE.findall(related):
        if (history_dir / slug / "brief-review.md").is_file():
            return True
    return False


def _inbox_status(text: str) -> str:
    """The inbox row status for a real-dialect entry. CONSUMED when the
    entry was read/acked, HELD only when it clearly awaits a human
    decision, RELEASED otherwise (and when unsure)."""
    lowered = text.lower()
    if "awaiting human" in lowered or "awaiting a human" in lowered:
        return "HELD"
    if any(word in lowered for word in ("ack", "consumed", "done", "ratified", "resolved")):
        return "CONSUMED"
    return "RELEASED"


# ---------------------------------------------------------------------------
# Parsers (pure: no DB access, no writes)
# ---------------------------------------------------------------------------


def _heading_status(rest: str) -> tuple[str, str]:
    """The status and annotation of a TASK_LIST heading's rest. The status
    is the first whitespace token with ``**`` stripped; the remainder is
    the arc-prose annotation (tolerated, never parsed)."""
    parts = rest.strip().split(None, 1)
    status = parts[0].strip("*") if parts else ""
    annotation = parts[1].strip() if len(parts) > 1 else ""
    return status, annotation


def parse_task_list(text: str) -> list[dict[str, Any]]:
    """Parse TASK_LIST.md into task entries (heading + body lines)."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        match = HEADING_RE.match(line)
        if match:
            if current is not None:
                entries.append(current)
            status, annotation = _heading_status(match.group(2))
            current = {
                "task_id": match.group(1),
                "status": status,
                "annotation": annotation,
                "goal": None,
                "desc": None,
                "scope": None,
                "goal_line": None,
                "task_type": None,
                "parent_task": None,
                "finding": None,
                "review_order": None,
                "related": None,
                "status_line": None,
                "gates": [],
            }
            continue
        if current is None:
            continue
        if (m := DESC_RE.match(line)) is not None:
            current["desc"] = m.group(1).strip()
        elif (m := SCOPE_RE.match(line)) is not None:
            current["scope"] = m.group(1).strip()
        elif (m := GOAL_RE.match(line)) is not None:
            current["goal_line"] = m.group(1).strip()
        elif (m := TASK_TYPE_RE.match(line)) is not None:
            current["task_type"] = m.group(1).strip()
        elif (m := PARENT_TASK_RE.match(line)) is not None:
            current["parent_task"] = m.group(1).strip()
        elif (m := FINDING_RE.match(line)) is not None:
            current["finding"] = m.group(1).strip()
        elif (m := REVIEW_ORDER_RE.match(line)) is not None:
            current["review_order"] = m.group(1).strip()
        elif (m := RELATED_RE.match(line)) is not None:
            current["related"] = m.group(1).strip()
        elif (m := STATUS_LINE_RE.match(line)) is not None:
            current["status_line"] = m.group(1).strip()
        elif (m := GATE_LINE_RE.match(line)) is not None:
            current["gates"].append({"gate": m.group(1), "verdict": m.group(2)})
        # Any other body line is charter prose: not imported, preserved in
        # the backup. It is not a skip — the entry is not prose-free.
    if current is not None:
        entries.append(current)
    for entry in entries:
        # Goal priority: Desc, then Scope (recent entries), then the old
        # Goal: line. They never co-occur in one entry.
        entry["goal"] = entry["desc"] or entry["scope"] or entry["goal_line"]
    return entries


def infer_form(entry: dict[str, Any], task_files: set[str],
               history_dir: Path) -> tuple[str | None, str | None]:
    """Infer the task's form from its TASK_LIST entry and its task dir.

    Artifact census first (``brief-review.md`` → snippet-review), then
    the Desc:/Scope: prose keywords for bugfix (the words fix/bug, or a
    Related line pointing at a parent review task), then the old signals
    (``Task type: fix`` / ``Parent task:`` / ``Review order:``). Both
    bugfix and snippet-review signals is ambiguous — the task is skipped,
    not guessed. Returns (form_id, reason-for-skip-or-None).
    """
    is_review = (
        entry.get("review_order") is not None
        or "brief-review.md" in task_files
    )
    is_fix = (
        entry.get("task_type") == "fix"
        or entry.get("parent_task") is not None
        or _desc_has_fix_bug(entry.get("desc") or entry.get("scope"))
        or _related_to_review_task(entry, history_dir)
    )
    if is_fix and is_review:
        return None, "ambiguous form signals (both fix and review)"
    if is_fix:
        return "bugfix", None
    if is_review:
        return "snippet-review", None
    return "feature", None


def parse_worklog(text: str) -> tuple[list[dict[str, Any]], str | None,
                                      list[str], list[str]]:
    """Parse worklog.md. Returns (entries, last phase marker, skipped
    lines, notes). Real entries are bold or dash lines with fuzzy times;
    old entries are ``[date time] agent: phase — entry`` lines (the phase
    marker is kept as a fallback phase source). A line that starts no
    entry is a continuation paragraph of the current entry; a line with
    no current entry is skipped and listed."""
    entries: list[dict[str, Any]] = []
    skipped: list[str] = []
    notes: list[str] = []
    last_phase: str | None = None
    current: dict[str, Any] | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = WORKLOG_RE.match(line)
        if match is not None:
            # Epoch seconds (design §3.1): the parsed timestamp is
            # converted at the parse site, not at the INSERT.
            when = iso_to_epoch(f"{match.group(1)}T{match.group(2)}:00+00:00")
            phase = match.group(4)
            if phase is not None:
                last_phase = phase
            current = {
                "created_at": when,
                "agent_id": match.group(3).strip(),
                "phase": phase,
                "entry": match.group(5).strip(),
            }
            entries.append(current)
            continue
        real = BOLD_WORKLOG_RE.match(line) or DASH_WORKLOG_RE.match(line)
        if real is not None:
            minutes, fuzzy = _fuzzy_minutes(real.group(3), real.group(4))
            if fuzzy:
                notes.append(
                    f"worklog.md:{lineno}: fuzzy time "
                    f"~{real.group(2)}:{real.group(3)}x → "
                    f"{real.group(2)}:{minutes:02d} (x replaced by 0)"
                )
            when = iso_to_epoch(
                f"{real.group(1)}T{real.group(2)}:{minutes:02d}:00+07:00"
            )
            title = real.group(6).rstrip("*").strip()
            current = {
                "created_at": when,
                "agent_id": real.group(5).split()[0].lower(),
                "phase": None,
                "entry": title,
            }
            entries.append(current)
            continue
        if current is not None:
            current["entry"] = current["entry"] + "\n" + line.strip()
            continue
        skipped.append(f"worklog.md:{lineno}: {line[:80]}")
    return entries, last_phase, skipped, notes


def parse_workers(text: str) -> tuple[list[dict[str, Any]], str | None, list[str]]:
    """Parse workers.md. Returns (claims, latest phase label, skipped
    lines). Real: a pipe-table ledger — the Phase column (by header, else
    the 5th column) and the highest ``#`` row is the latest claim. Old:
    DECLARED rows."""
    claims: list[dict[str, Any]] = []
    skipped: list[str] = []
    latest_phase: str | None = None
    latest_row_no = -1
    header: list[str] | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = DECLARED_RE.match(line)
        if match is not None:
            tokens = [t.strip() for t in match.group(3).split(",") if t.strip()]
            claims.append({
                "phase": match.group(1),
                "worker_id": match.group(2),
                "resource_tokens": tokens,
                "row_no": len(claims),
            })
            latest_phase = match.group(1)
            latest_row_no = len(claims) - 1
            continue
        if not line.strip().startswith("|"):
            skipped.append(f"workers.md:{lineno}: {line[:80]}")
            continue
        cells = _pipe_cells(line)
        if _is_pipe_separator(cells):
            continue
        if _is_pipe_header(cells):
            # A header row (some tables have one; most real ones do not).
            # A repeated header restarts the table: re-read it.
            header = cells
            continue
        phase_idx = _find_col(header, ["phase"], 4)
        worker_idx = _find_col(header, ["worker"], 1)
        tokens_idx = _find_col(header, ["resource"], 6)
        phase = cells[phase_idx] if phase_idx is not None and phase_idx < len(cells) else ""
        worker_cell = cells[worker_idx] if worker_idx is not None and worker_idx < len(cells) else ""
        tokens_cell = cells[tokens_idx] if tokens_idx is not None and tokens_idx < len(cells) else ""
        row_no = len(claims)
        try:
            row_no = int(cells[0])
        except (ValueError, IndexError):
            pass
        backticked = re.search(r"`([^`]+)`", worker_cell)
        worker_id = (
            backticked.group(1) if backticked is not None
            else (worker_cell.split()[0] if worker_cell.split() else "")
        )
        tokens = [t.strip() for t in tokens_cell.split(",") if t.strip()]
        claims.append({
            "phase": _strip_phase_paren(phase),
            "worker_id": worker_id,
            "resource_tokens": tokens,
            "row_no": row_no,
        })
        if row_no >= latest_row_no:
            latest_row_no = row_no
            latest_phase = _strip_phase_paren(phase)
    return claims, latest_phase, skipped


def parse_qa(text: str) -> tuple[list[dict[str, Any]], str | None, list[str]]:
    """Parse qa.md. Returns (qa rows, manual-test decision, skipped
    lines). Real: a pipe-table Q&A — the answer cell's content decides
    the status (answered → ANSWERED, empty/none → OPEN). Old: ``Q<n>:`` /
    ``A<n>:`` lines; ``Manual-test decision: <CAMPAIGN|WAIVE>``."""
    questions: dict[int, dict[str, Any]] = {}
    skipped: list[str] = []
    manual_test: str | None = None
    header: list[str] | None = None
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
        elif line.strip().startswith("|"):
            cells = _pipe_cells(line)
            if _is_pipe_separator(cells):
                continue
            if _is_pipe_header(cells):
                header = cells
                continue
            qn_idx = _find_col(header, ["q"], 0)
            q_idx = _find_col(header, ["question"], 1)
            a_idx = _find_col(header, ["answer"], 2)
            qn_cell = cells[qn_idx] if qn_idx is not None and qn_idx < len(cells) else ""
            am = re.match(r"A(\d+)", qn_cell.strip())
            if am is not None:
                # An answer-detail row: it continues the matching question's
                # answer (the real tables carry Q and A as separate rows).
                num = int(am.group(1))
                if num not in questions:
                    skipped.append(f"qa.md:{lineno}: answer without question A{num}")
                    continue
                detail = " ".join(c for c in cells[1:] if c.strip())
                if detail:
                    prev = questions[num]["answer"]
                    questions[num]["answer"] = (
                        f"{prev}\n{detail}" if prev else detail
                    )
                    questions[num]["status"] = "ANSWERED"
                continue
            qm = re.match(r"Q(\d+)", qn_cell.strip())
            if qm is None:
                skipped.append(f"qa.md:{lineno}: {line[:80]}")
                continue
            num = int(qm.group(1))
            if num in questions:
                skipped.append(f"qa.md:{lineno}: duplicate Q{num}")
                continue
            question = cells[q_idx] if q_idx is not None and q_idx < len(cells) else ""
            answer = cells[a_idx] if a_idx is not None and a_idx < len(cells) else ""
            answered = bool(answer.strip()) and answer.strip().lower() != "none"
            questions[num] = {
                "question": question.strip(),
                "answer": answer.strip() if answered else None,
                "status": "ANSWERED" if answered else "OPEN",
            }
        else:
            skipped.append(f"qa.md:{lineno}: {line[:80]}")
    rows = [questions[num] for num in sorted(questions)]
    return rows, manual_test, skipped


def parse_review(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse review.md. Returns (reviews rows, skipped lines). Real: a
    pipe-table of findings plus ``### Pass complete`` (a PASS verdict row
    for the review phase; findings accumulate into it). Old: ``PASS
    <phase>`` / ``FAIL <phase>`` verdict lines; ``F<n>: <text> —
    <verdict>`` finding lines."""
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    current: dict[str, Any] | None = None
    header: list[str] | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if (m := PASS_COMPLETE_RE.match(line)) is not None:
            if current is None:
                current = {"phase": None, "verdict": "PASS",
                           "reviewer": None, "findings": []}
                rows.append(current)
            else:
                current["verdict"] = "PASS"
            continue
        if line.startswith("#"):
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
        elif line.strip().startswith("|"):
            cells = _pipe_cells(line)
            if _is_pipe_separator(cells):
                continue
            if _is_pipe_header(cells):
                header = cells
                continue
            fn_idx = _find_col(header, ["f"], 0)
            text_idx = _find_col(header, ["finding", "text", "issue", "description"], 3)
            verdict_idx = _find_col(header, ["verdict", "status", "resolution"], 4)
            fn_cell = cells[fn_idx] if fn_idx is not None and fn_idx < len(cells) else ""
            fm = re.match(r"F(\d+)", fn_cell.strip())
            if fm is None:
                skipped.append(f"review.md:{lineno}: {line[:80]}")
                continue
            if current is None:
                current = {"phase": None, "verdict": None, "reviewer": None, "findings": []}
                rows.append(current)
            finding_text = cells[text_idx] if text_idx is not None and text_idx < len(cells) else ""
            verdict_cell = cells[verdict_idx] if verdict_idx is not None and verdict_idx < len(cells) else ""
            verdict = verdict_cell.strip().split()[0].strip("*") if verdict_cell.strip() else "OPEN"
            current["findings"].append({
                "finding": f"F{fm.group(1)}",
                "text": finding_text.strip(),
                "verdict": verdict,
            })
        else:
            skipped.append(f"review.md:{lineno}: {line[:80]}")
    return rows, skipped


def parse_manual_testing(text: str) -> str | None:
    """Parse manual-testing.md. Returns the verdict, or None. The old
    ``Verdict:`` line wins when present; otherwise the verdict-table
    decides by majority (a tie records no verdict). The table has two
    real shapes — the 5-column ``| An | Assertion | Expected | Observed |
    Verdict |`` and the 4-column ``| MTn … | assertion | **PASS** |
    evidence |`` — and mostly no header row, so the verdict is read
    from whichever cell is exactly PASS/FAIL (``**``-wrapped or bare),
    not from a header-named column."""
    for line in text.splitlines():
        match = MANUAL_VERDICT_RE.match(line)
        if match is not None:
            return match.group(1)
    tallies: dict[str, int] = {}
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = _pipe_cells(line)
        if _is_pipe_separator(cells) or _is_pipe_header(cells):
            continue
        for cell in cells:
            verdict = cell.strip().strip("*").strip().upper()
            if verdict in ("PASS", "FAIL"):
                tallies[verdict] = tallies.get(verdict, 0) + 1
                break
    if not tallies:
        return None
    if tallies.get("PASS", 0) == tallies.get("FAIL", 0):
        return None
    return "PASS" if tallies.get("PASS", 0) > tallies.get("FAIL", 0) else "FAIL"


def parse_inbox(text: str, task_id: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse an inbox.md. Returns (rows, skipped lines). ``task_id`` is
    the owning task for a per-task file; for the top-level file it is
    None and old-format rows carry their own task id while real-dialect
    rows (which carry none) are skipped. Real dialects: bracket-prose,
    pipe-table, dash-list, SHUTDOWN."""
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    header: list[str] | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = INBOX_RE.match(line)
        if match is not None:
            rows.append({
                "status": match.group(1), "sender": match.group(2),
                "recipient_role": match.group(3), "message_type": match.group(4),
                "task_id": match.group(5), "body": _body_json(match.group(6)),
            })
            continue
        if (m := BRACKET_INBOX_RE.match(line)) is not None:
            if task_id is None:
                skipped.append(f"inbox.md:{lineno}: bracket-prose row without a task id")
                continue
            sender = m.group(5).strip()
            recipient = m.group(6).strip()
            tag = (m.group(7) or "").strip()
            body = m.group(8).strip()
            rows.append({
                "status": _inbox_status(f"{tag} {body}"),
                "sender": sender,
                "recipient_role": recipient.split()[0] if recipient.split() else "plane",
                "message_type": (tag.lower().replace(" ", "_") if tag else "message"),
                "task_id": task_id,
                "body": {"text": body},
            })
            continue
        if (m := DASH_INBOX_RE.match(line)) is not None:
            if task_id is None:
                skipped.append(f"inbox.md:{lineno}: dash-list row without a task id")
                continue
            sender = m.group(2).strip()
            body = m.group(3).strip()
            rows.append({
                "status": _inbox_status(body),
                "sender": sender,
                "recipient_role": "worker" if sender.lower().startswith("plane") else "plane",
                "message_type": "decision" if "kind:decision" in body else "message",
                "task_id": task_id,
                "body": {"text": body},
            })
            continue
        if (m := SHUTDOWN_RE.match(line)) is not None:
            if task_id is None:
                skipped.append(f"inbox.md:{lineno}: SHUTDOWN marker without a task id")
                continue
            rows.append({
                "status": "RELEASED",
                "sender": "operator",
                "recipient_role": "plane",
                "message_type": "shutdown",
                "task_id": task_id,
                "body": {"text": m.group(1).strip()},
            })
            continue
        if line.strip().startswith("|"):
            if task_id is None:
                skipped.append(f"inbox.md:{lineno}: pipe-table row without a task id")
                continue
            cells = _pipe_cells(line)
            if _is_pipe_separator(cells):
                continue
            if _is_pipe_header(cells):
                header = cells
                continue
            sender_idx = _find_col(header, ["sender"], 1)
            message_idx = _find_col(header, ["message"], 2)
            sender = cells[sender_idx] if sender_idx is not None and sender_idx < len(cells) else ""
            message = cells[message_idx] if message_idx is not None and message_idx < len(cells) else ""
            if not sender and not message:
                skipped.append(f"inbox.md:{lineno}: {line[:80]}")
                continue
            rows.append({
                "status": _inbox_status(message),
                "sender": sender.strip(),
                "recipient_role": "worker" if sender.strip().lower().startswith("plane") else "plane",
                "message_type": "message",
                "task_id": task_id,
                "body": {"text": message.strip()},
            })
            continue
        skipped.append(f"inbox.md:{lineno}: {line[:80]}")
    return rows, skipped


def parse_notices(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse the top-level _runner-notices.md. Returns (rows, skipped
    lines). Real: chunked on notice heads — one head is one notice row,
    the body (``==`` blocks, sha evidence, row echoes) is a structured
    payload. Old: ``NOTICE <role> <type> <task-slug> | <body>`` lines.
    Body lines that belong to a notice are folded into its payload, not
    listed as per-line skips."""
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    current: dict[str, Any] | None = None
    body: dict[str, Any] | None = None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        match = NOTICE_RE.match(line)
        if match is not None:
            rows.append({
                "recipient_role": match.group(1), "notice_type": match.group(2),
                "task_id": match.group(3), "body": _body_json(match.group(4)),
                "is_pending": True,
            })
            current = None
            body = None
            continue
        head = NOTICE_HEAD_RE.match(line)
        if head is not None:
            if current is not None:
                rows.append(current)
            role = head.group(3)
            body = {"summary": head.group(5), "changed": [], "evidence": [],
                    "rows": [], "raw": []}
            current = {
                "recipient_role": "worker" if role.startswith("worker") else "plane",
                "notice_type": head.group(4),
                "task_id": "",
                "body": body,
                "is_pending": head.group(1) == " ",
            }
            continue
        if current is not None and body is not None:
            if (m := NOTICE_CHANGED_RE.match(line)) is not None:
                body["changed"].append(m.group(1))
                if not current["task_id"]:
                    current["task_id"] = m.group(1)
                continue
            if (m := NOTICE_SHA_RE.match(line)) is not None:
                body["evidence"].append({"sha": m.group(1), "file": m.group(2)})
                continue
            if (m := NOTICE_ROW_RE.match(line)) is not None:
                body["rows"].append({
                    "row": int(m.group(1)), "worker": m.group(2),
                    "phase": m.group(3), "arc": m.group(4).strip(),
                })
                continue
            if line.startswith(" ") or line.startswith("\t"):
                body["raw"].append(line.strip())
                continue
            skipped.append(f"_runner-notices.md:{lineno}: {line[:80]}")
            continue
        skipped.append(f"_runner-notices.md:{lineno}: {line[:80]}")
    if current is not None:
        rows.append(current)
    return rows, skipped


def resolve_phase(form: dict[str, Any], task_status: str,
                  workers_phase: str | None,
                  worklog_phase: str | None) -> str | None:
    """Resolve the task's current phase. The workers table's latest claim
    is the anchor; the worklog's last phase marker is the fallback
    anchor; the form's first phase is the last resort. An anchor whose
    declared status already equals the TASK_LIST status is the current
    phase; otherwise the task has moved past it, and the current phase is
    the first later phase in the form's order carrying that status (so a
    DELIVERED task resolves to ``delivered`` and an IN_REVIEW review task
    to ``adjudication``). Returns None when no anchor resolves — the task
    is skipped (decision #14)."""
    phases = form.get("phases") or []
    names = [entry.get("phase") for entry in phases]
    by_name = {entry.get("phase"): entry for entry in phases}
    form_phase_names = names

    def _from_anchor(anchor: str | None) -> str | None:
        if anchor is None:
            return None
        phase = _normalize_workers_phase(anchor, form.get("form_id", ""), form_phase_names)
        if phase is None:
            # A worklog marker names a form phase directly.
            phase = anchor if anchor in form_phase_names else None
        if phase is None:
            return None
        if by_name.get(phase, {}).get("status") == task_status:
            return phase
        if phase in names:
            for entry in phases[names.index(phase) + 1:]:
                if entry.get("status") == task_status:
                    return entry.get("phase")
        return None

    for anchor in (workers_phase, worklog_phase):
        resolved = _from_anchor(anchor)
        if resolved is not None:
            return resolved
    if phases:
        first = phases[0].get("phase")
        if by_name.get(first, {}).get("status") == task_status:
            return first
    return None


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
    # The form's JSON columns are stored as TEXT (design §3.1): parse them
    # back into lists at the fetch site.
    return parse_json_fields(row, "phases", "gates", "artifacts")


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
    imported and the gap is listed in the receipt. On resume, the worker
    holding the current-phase claim backfills it via submit_artifact
    (worker-only; the plane cannot). Transition/ratify refuse until it
    exists.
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
    use_actor("system")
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
            f"no such project: {project_id!r} — add the project first"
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
    notes: list[str] = []
    workers_by_task: dict[str, list[str]] = {}
    inbox_rows: list[dict[str, Any]] = []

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
            skipped.append({"task_id": task_id, "reason": "no Desc/Scope/Goal line in the TASK_LIST entry"})
            continue
        try:
            created = iso_to_epoch(f"{task_id[:10]}T00:00:00+00:00")
        except ValueError:
            skipped.append({"task_id": task_id, "reason": "task id does not start with a date"})
            continue
        task_dir = history_dir / task_id
        task_files: set[str] = set()
        if task_dir.is_dir():
            task_files = {p.name for p in task_dir.iterdir() if p.is_file()}
        form_id, form_reason = infer_form(entry, task_files, history_dir)
        if form_id is None:
            skipped.append({"task_id": task_id, "reason": form_reason or "form could not be inferred"})
            continue
        form = _load_form(engine, form_id)
        form_phase_names = [e.get("phase") for e in form.get("phases") or []]

        # Per-task files (workers first: the phase source).
        worklog, last_phase, wl_skipped, wl_notes = ([], None, [], [])
        if (task_dir / "worklog.md").is_file():
            worklog, last_phase, wl_skipped, wl_notes = parse_worklog(
                (task_dir / "worklog.md").read_text(encoding="utf-8"))
        skipped.extend({"task_id": task_id, "reason": s} for s in wl_skipped)
        notes.extend(f"{task_id}: {n}" for n in wl_notes)
        claims, latest_phase, cl_skipped = ([], None, [])
        if (task_dir / "workers.md").is_file():
            claims, latest_phase, cl_skipped = parse_workers(
                (task_dir / "workers.md").read_text(encoding="utf-8"))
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
        task_inbox_rows, ib_skipped = ([], [])
        if (task_dir / "inbox.md").is_file():
            task_inbox_rows, ib_skipped = parse_inbox(
                (task_dir / "inbox.md").read_text(encoding="utf-8"), task_id=task_id)
        skipped.extend({"task_id": task_id, "reason": s} for s in ib_skipped)

        # Phase: workers table, then the worklog's last marker, then the
        # form's first phase — resolved against the TASK_LIST status
        # (decision #14). The TASK_LIST **Status** line is a cross-check
        # only: a contradiction is noted, never a skip.
        phase = resolve_phase(form, entry["status"], latest_phase, last_phase)
        if phase is None:
            skipped.append({
                "task_id": task_id,
                "reason": f"phase could not be determined (workers phase "
                          f"{latest_phase!r}, worklog phase {last_phase!r}) "
                          f"for status {entry['status']!r}",
            })
            continue
        if entry.get("status_line"):
            mentioned = [
                name for name in form_phase_names
                if name and re.search(rf"\b{re.escape(name)}\b", entry["status_line"])
            ]
            for name in mentioned:
                if name != phase and _phase_entry(form, name) is not None \
                        and _phase_entry(form, name).get("status") == entry["status"]:
                    notes.append(
                        f"{task_id}: TASK_LIST Status line mentions phase "
                        f"{name!r}, resolved phase is {phase!r}"
                    )

        # Claims: the live claim restores as EXECUTING (already granted in
        # v6); anything else is RELEASED (its phase moved on, or the task
        # is terminal). A row for an unknown phase is skipped, not guessed.
        claim_rows = []
        for claim in claims:
            claim_phase = _normalize_workers_phase(
                claim["phase"], form_id, form_phase_names)
            if claim_phase is None:
                skipped.append({
                    "task_id": task_id,
                    "reason": f"workers.md row for unknown phase {claim['phase']!r}",
                })
                continue
            if entry["status"] in TERMINAL_STATUSES:
                status = "RELEASED"
            elif claim_phase == phase:
                status = "EXECUTING"
            else:
                status = "RELEASED"
            claim_rows.append({
                "phase": claim_phase, "worker_id": claim["worker_id"],
                "resource_tokens": claim["resource_tokens"], "status": status,
            })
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
        # commits.md is dropped from the import (not parsed, not unmatched);
        # inbox.md is parsed, not a document artifact.
        artifacts_by_name = {
            art.get("name"): art for art in form.get("artifacts") or []
            if art.get("kind") == "document"
        }
        artifact_rows: list[dict[str, Any]] = []
        if task_dir.is_dir():
            for path in sorted(task_dir.iterdir()):
                if not path.is_file() or path.name in (
                    "worklog.md", "workers.md", "qa.md", "review.md",
                    "manual-testing.md", "commits.md", "inbox.md",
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
        inbox_rows.extend(task_inbox_rows)
        tasks.append(task)

    # Top-level coordination files (rows carry their task id).
    if (history_dir / "inbox.md").is_file():
        top_inbox, inbox_skipped = parse_inbox(
            (history_dir / "inbox.md").read_text(encoding="utf-8"))
        inbox_rows.extend(top_inbox)
        skipped.extend({"task_id": "", "reason": s} for s in inbox_skipped)
    notice_rows, notice_skipped = ([], [])
    if (history_dir / "_runner-notices.md").is_file():
        notice_rows, notice_skipped = parse_notices(
            (history_dir / "_runner-notices.md").read_text(encoding="utf-8"))
    skipped.extend({"task_id": "", "reason": s} for s in notice_skipped)
    imported_ids = {t["task_id"] for t in tasks}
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
    # Imported rows carry the task's own time (the task-id date) as
    # created_at — the history files record no finer timestamp for them.
    task_created = {t["task_id"]: t["created_at"] for t in tasks}
    manifest_sha = _file_sha256(backup_dir / "manifest.json")
    with engine.transaction():
        for task in tasks:
            engine.execute(
                """INSERT INTO tasks
                   (task_id, project_id, form_id, form_version, status, phase, goal,
                    created_at, last_action_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (task["task_id"], task["project_id"], task["form_id"], task["form_version"],
                 task["status"], task["phase"], task["goal"], task["created_at"],
                 task["created_at"]),
            )
            for claim in task["claims"]:
                engine.execute(
                    """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status, created_at)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (task["task_id"], claim["worker_id"], claim["phase"],
                     json.dumps(claim["resource_tokens"]), claim["status"], task["created_at"]),
                )
            for decision in task["decisions"]:
                engine.execute(
                    """INSERT INTO decisions (task_id, gate, verdict, decided_by, status, created_at)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (task["task_id"], decision["gate"], decision["verdict"],
                     decision["decided_by"], decision["status"], task["created_at"]),
                )
            for review in task["reviews"]:
                engine.execute(
                    """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings, created_at)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (task["task_id"], review["phase"], review["reviewer"],
                     review["verdict"], json.dumps(review["findings"]), task["created_at"]),
                )
            for qa in task["qa"]:
                engine.execute(
                    """INSERT INTO qa (task_id, question, answer, status, created_at)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (task["task_id"], qa["question"], qa["answer"], qa["status"], task["created_at"]),
                )
            for entry in task["worklog"]:
                engine.execute(
                    """INSERT INTO worklog (task_id, agent_id, entry, created_at)
                       VALUES (%s, %s, %s, %s)""",
                    (task["task_id"], entry["agent_id"], entry["entry"], entry["created_at"]),
                )
            for artifact in task["artifacts"]:
                engine.execute(
                    """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref, created_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (task["task_id"], artifact["name"], artifact["phase"],
                     artifact["kind"], artifact["required"], artifact["content_ref"], task["created_at"]),
                )
        for row in kept_inbox:
            engine.execute(
                """INSERT INTO inbox (task_id, sender, recipient_role, message_type, body, status, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (row["task_id"], row["sender"], row["recipient_role"], row["message_type"],
                 json.dumps(row["body"]), row["status"],
                 task_created.get(row["task_id"], now_epoch())),
            )
        for row in kept_notices:
            engine.execute(
                """INSERT INTO notices (task_id, recipient_role, notice_type, body, is_pending, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (row["task_id"], row["recipient_role"], row["notice_type"],
                 json.dumps(row["body"]), bool(row["is_pending"]),
                 task_created.get(row["task_id"], now_epoch())),
            )
        receipt = engine.fetchone(
            """INSERT INTO import_receipts
               (project_id, history_path, backup_path, backup_manifest_sha,
                counts, skipped, missing, unmatched_files, status, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'completed', %s)
               RETURNING receipt_id""",
            (project_id, str(history_dir), str(backup_dir), manifest_sha,
             json.dumps(counts), json.dumps(skipped), json.dumps(missing),
             json.dumps(unmatched_files), now_epoch()),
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
        "notes": notes,
        "workers": sorted({w for ws in workers_by_task.values() for w in ws}),
        "not_read": list(TOP_LEVEL_NOT_READ),
    }
