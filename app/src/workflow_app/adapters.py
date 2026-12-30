"""Per-harness spawn adapters (Phase 7, Layer 2 Q1).

One pluggable adapter per harness, with a fixed interface (spawn / stop /
is_alive / rejoin). The app owns the shared rules (spawn mode, no-fix-worker,
grant binding — enforced in plane.spawn, the rules half); the adapter owns
only the harness mechanics. A new harness is a new adapter class + one line
in get_adapter — no shared-code changes.

The spawned agent is a detached, non-interactive agent process (codex exec /
claude --print) that runs to completion: it connects to the app over MCP,
loads its role instructions, declares its role, claims the task phase, and
does the work. Its prompt is the minimal boot instruction + the assignment
(role, task_id, phase).

Verification limits (probed 2026-12-09): Codex 0.164.0-alpha.9 is installed;
`codex exec` starts, emits thread.started with a thread_id, then fails to
reach the model (401 Unauthorized against api.openai.com — no auth on this
VM). So the Codex adapter mechanics are verifiable live but not model work.
Claude is not installed — its adapter is built from the documented CLI form
(`claude --print`, `claude --resume <session-id>`) and cannot be verified
live here. Both limits tie to the replacement bar (Enforcement proven on
the local PC).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workflow_app.bootstrap import BOOT_INSTRUCTION
from workflow_app.db import Engine, now_epoch, parse_json, use_actor
from workflow_app.roles import (
    REVIEWER_ROLE_REFUSAL,
    agent_from_cmdline,
    pid_alive,
    proc_cmdline,
    terminate_process_tree,
)

# Sandbox policy for spawned workers (a harness mechanic, not a design
# decision): --approve-for-me routes approval requests through automatic
# review using the workspace-write sandbox, because a non-interactive worker
# cannot answer prompts. Do NOT also pass -s workspace-write: Codex
# 0.164 rejects --sandbox together with --approve-for-me (the latter
# already implies workspace-write). The domain guard is the containment
# for what the worker may touch, not the sandbox.
CODEX_SANDBOX = "workspace-write"


@dataclass
class SpawnResult:
    """What spawn() returned: the process and how to reach it again."""

    pid: int
    harness: str
    session_id: str | None
    log_path: str
    command: list[str]


class AdapterError(ValueError):
    """The adapter cannot do what was asked (missing binary, bad session)."""


class Adapter:
    """The fixed adapter interface. Harness mechanics only."""

    harness: str = ""

    def spawn(
        self, role: str, task_id: str, phase: str, prompt: str, cwd: str, log_dir: str
    ) -> SpawnResult:
        raise NotImplementedError

    def stop(self, pid: int) -> bool:
        """Terminate a spawned agent and its children (process group on
        POSIX, taskkill /T /F on Windows). Returns False when already gone."""
        return terminate_process_tree(pid)

    def is_alive(self, pid: int) -> bool:
        """True iff the pid is alive AND it is still the harness agent process."""
        if not pid_alive(pid):
            return False
        return self._is_agent_process(pid)

    def _is_agent_process(self, pid: int) -> bool:
        return agent_from_cmdline(proc_cmdline(pid)) == self.harness

    def rejoin(
        self, session_id: str, prompt: str, cwd: str, log_dir: str,
        role: str | None = None,
    ) -> SpawnResult:
        raise NotImplementedError


def _proc_cmdline(pid: int) -> str:
    return proc_cmdline(pid)


def _log_path(log_dir: str, task_id: str, phase: str) -> Path:
    d = Path(log_dir)
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return d / f"{task_id}-{phase}-{stamp}.log"


def _wait_for_session(log_path: Path, key: str, timeout_s: float = 5.0) -> str | None:
    """Read the log until a line carries the session id (key), or the timeout.
    Codex emits {"type": "thread.started", "thread_id": ...} first; Claude
    stream-json events carry session_id."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(event, dict):
                if event.get("type") == "thread.started" and event.get("thread_id"):
                    return str(event["thread_id"])
                if key in event and event.get(key):
                    return str(event[key])
        time.sleep(0.2)
    return None


def _prepare_launch(
    command: list[str], windows: bool | None = None,
) -> tuple[list[str], str | None]:
    """Resolve the launch argv + optional stdin text.

    Windows .cmd/.bat shims go through ``cmd.exe /c call`` — a newline
    inside an argument is a command boundary there, so a multi-line
    prompt was truncated at the first newline and the assignment never
    reached the harness (2026-12-30 defect). On that path the prompt
    (last multi-line argument) moves to stdin instead: codex exec
    reads instructions from stdin when the prompt arg is ``-``, claude
    --print reads piped stdin when no prompt arg is given. Other
    multi-line arguments are flattened (content kept, one line).
    """
    launch = _resolve_launch_command(command, windows=windows)
    is_windows = (os.name == "nt") if windows is None else windows
    if not is_windows or len(launch) < 4 or launch[1:4] != ["/d", "/c", "call"]:
        return launch, None
    stdin_text: str | None = None
    prepared: list[str] = []
    head = Path(str(command[0])).name.lower() if command else ""
    for arg in launch:
        if "\n" in arg or "\r" in arg:
            if stdin_text is None and arg == launch[-1]:
                stdin_text = arg
                if "codex" in head:
                    prepared.append("-")
                elif prepared and prepared[-1] == "--":
                    prepared.pop()
                # claude: omit the prompt arg, stdin carries it.
                continue
            arg = " ".join(arg.split())
        prepared.append(arg)
    return prepared, stdin_text


def _launch(
    command: list[str], cwd: str, log_path: Path,
    role: str | None = None,
) -> subprocess.Popen:
    """Start a detached agent process (new session, output to the log).

    ``role`` sets WORKFLOW_MCP_ROLE in the child environment so the
    harness-spawned workflow MCP server exposes only that role's tools
    (context-tax role filter activation: the env is read when the MCP
    server starts, which the harness does as a child of this process).
    """
    launch_command, stdin_text = _prepare_launch(command)
    log_file = log_path.open("ab")
    try:
        env = dict(os.environ)
        if role:
            env["WORKFLOW_MCP_ROLE"] = role
        options: dict[str, Any] = {
            "cwd": cwd,
            "stdin": subprocess.PIPE if stdin_text is not None
                     else subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
            "env": env,
        }
        if os.name == "nt":
            options["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
        else:
            options["start_new_session"] = True
        proc = subprocess.Popen(launch_command, **options)
        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
            except (BrokenPipeError, OSError):
                pass
            finally:
                proc.stdin.close()
    finally:
        log_file.close()
    return proc


def _resolve_launch_command(
    command: list[str], windows: bool | None = None,
) -> list[str]:
    """Resolve Windows npm/shell shims into a directly spawnable command.

    CreateProcess does not execute .cmd/.bat or .ps1 files directly, and npm
    installs the harness CLIs as .cmd shims on Windows. POSIX commands pass
    through unchanged."""
    if not ((os.name == "nt") if windows is None else windows) or not command:
        return command
    head = str(command[0])
    resolved = shutil.which(head) or head
    suffix = Path(resolved).suffix.lower()
    if suffix in (".cmd", ".bat"):
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        return [comspec, "/d", "/c", "call", resolved, *command[1:]]
    if suffix == ".ps1":
        powershell = (
            shutil.which("powershell.exe")
            or shutil.which("pwsh.exe")
            or "powershell.exe"
        )
        return [
            powershell, "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", resolved, *command[1:],
        ]
    return [resolved, *command[1:]]


class CodexAdapter(Adapter):
    """Codex (codex exec). Verified live: the process starts and emits
    thread.started; model work is not verifiable on this VM (no auth)."""

    harness = "codex"

    def _command(self, prompt: str, cwd: str) -> list[str]:
        # No -s flag: --approve-for-me already implies workspace-write, and
        # Codex 0.164 rejects --sandbox together with --approve-for-me.
        return [
            "codex",
            "exec",
            "--skip-git-repo-check",
            "-C",
            cwd,
            "--json",
            "--approve-for-me",
            prompt,
        ]

    def spawn(
        self, role: str, task_id: str, phase: str, prompt: str, cwd: str, log_dir: str
    ) -> SpawnResult:
        log = _log_path(log_dir, task_id, phase)
        command = self._command(prompt, cwd)
        proc = _launch(command, cwd, log, role=role)
        session_id = _wait_for_session(log, "thread_id")
        return SpawnResult(proc.pid, "codex", session_id, str(log), command)

    def rejoin(
        self, session_id: str, prompt: str, cwd: str, log_dir: str,
        role: str | None = None,
    ) -> SpawnResult:
        log = _log_path(log_dir, f"rejoin-{session_id[:8]}", "resume")
        command = [
            "codex",
            "exec",
            "resume",
            session_id,
            "--skip-git-repo-check",
            "-C",
            cwd,
            "--json",
            "--approve-for-me",
            prompt,
        ]
        proc = _launch(command, cwd, log, role=role)
        return SpawnResult(proc.pid, "codex", session_id, str(log), command)


class ClaudeAdapter(Adapter):
    """Claude Code (claude --print). Built from the documented CLI form;
    NOT verifiable live here (no claude binary on this VM)."""

    harness = "claude"

    def _command(self, prompt: str, cwd: str) -> list[str]:
        return ["claude", "--print", "--verbose", "--output-format", "stream-json", "--allowedTools", "mcp__workflow", "--", prompt]

    def spawn(
        self, role: str, task_id: str, phase: str, prompt: str, cwd: str, log_dir: str
    ) -> SpawnResult:
        log = _log_path(log_dir, task_id, phase)
        command = self._command(prompt, cwd)
        proc = _launch(command, cwd, log, role=role)
        session_id = _wait_for_session(log, "session_id")
        return SpawnResult(proc.pid, "claude", session_id, str(log), command)

    def rejoin(
        self, session_id: str, prompt: str, cwd: str, log_dir: str,
        role: str | None = None,
    ) -> SpawnResult:
        log = _log_path(log_dir, f"rejoin-{session_id[:8]}", "resume")
        command = [
            "claude",
            "--resume",
            session_id,
            "--print",
            "--verbose",
            "--output-format",
            "stream-json",
            "--allowedTools",
            "mcp__workflow",
            "--",
            prompt,
        ]
        proc = _launch(command, cwd, log, role=role)
        return SpawnResult(proc.pid, "claude", session_id, str(log), command)


def get_adapter(harness: str) -> Adapter:
    """The adapter for a harness name. A new harness is a new class + one line here."""
    for cls in (CodexAdapter, ClaudeAdapter):
        if cls.harness == harness:
            return cls()
    raise AdapterError(f"no spawn adapter for harness {harness!r} (known: codex, claude)")


def build_worker_prompt(
    role: str, task_id: str, phase: str, form_id: str, form_version: int,
    review_id: int | None = None,
) -> str:
    """The spawn prompt: the minimal boot instruction + the assignment.

    Worker spawn only: there is no reviewer role to spawn — review is
    the plane's review-subagent (a plane subagent) and record_review
    is plane-called, so a reviewer prompt is refused by name.
    """
    if role == "reviewer":
        raise AdapterError(REVIEWER_ROLE_REFUSAL)
    return (
        BOOT_INSTRUCTION
        + f"\n\nYour assignment: role {role}, task {task_id} (form {form_id}, "
        f"version {form_version}), phase {phase}. Call declare_role with that "
        f"role and task_id, claim the task's phase {phase!r} with the claim "
        "tool, then do the work for that phase through the MCP tools."
    )


# --- spawn fail-fast: boot-time adapter exec check ---------------------------

SPAWN_MAX_ATTEMPTS = 5
SPAWN_BACKOFF_BASE_SECONDS = 30
SPAWN_BACKOFF_CAP_SECONDS = 900


def spawn_backoff_seconds(attempts: int) -> int:
    """Retry delay after `attempts` failed spawns (30s doubling, cap 15m)."""
    return min(SPAWN_BACKOFF_CAP_SECONDS,
               SPAWN_BACKOFF_BASE_SECONDS * (2 ** max(0, attempts - 1)))


def adapter_exec_path(engine: Engine, harness: str) -> str | None:
    """The harness binary this node would spawn with, or None if missing.

    Codex honours config codex_binary_path (empty = PATH lookup, the
    queue-wake rule); Claude honours claude_binary_path when set.
    """
    configured = None
    try:
        row = engine.fetchone(
            """SELECT config_value FROM config WHERE scope = 'global'
               AND project_id IS NULL AND config_key = %s""",
            (f"{harness}_binary_path",),
        )
        if row is not None:
            value = parse_json(row.get("config_value"))
            configured = str(value).strip() if value else None
    except Exception:  # noqa: BLE001 — pre-config DB: PATH lookup only
        configured = None
    name = configured or harness
    found = shutil.which(name)
    if found:
        return found
    # A configured absolute path that exists but is not on PATH.
    if configured and os.path.isfile(configured) and os.access(configured, os.X_OK):
        return configured
    return None


def check_spawn_exec(
    engine: Engine, harness: str, node_id: str | None = None,
    *, notify: bool = True,
) -> dict[str, Any]:
    """Boot-time adapter exec check for this node (fail-fast).

    Missing exec = a board-visible spawn_unavailable notice to the
    plane ("spawn unavailable, manual boot is the path"), deduped per
    harness+node while pending. Returns {available, harness, exec,
    message, notice_id}.
    """
    from workflow_app.audit import record_audit

    exec_path = adapter_exec_path(engine, harness)
    if exec_path:
        return {"available": True, "harness": harness, "exec": exec_path,
                "message": f"spawn exec available: {exec_path}",
                "notice_id": None}
    message = (
        f"spawn unavailable on node {node_id or '(unknown)'}: no "
        f"{harness!r} executable found (config {harness}_binary_path / "
        "PATH) — manual boot is the path; spawn notices dead-letter "
        "with zero retry until the exec exists"
    )
    notice_id = None
    if notify:
        pending_spawn = engine.fetchone("SELECT COUNT(*) AS n FROM notices WHERE notice_type='spawn' AND is_pending")
        if not pending_spawn or not pending_spawn.get("n"):
            return {"available": False, "harness": harness, "exec": None, "message": message, "notice_id": None, "skipped": "no pending spawn"}
        use_actor("system")
        for row in engine.fetchall(
            """SELECT notice_id, body FROM notices
               WHERE notice_type = 'spawn_unavailable'"""
        ):
            body = parse_json(row.get("body")) or {}
            if isinstance(body, dict) and body.get("harness") == harness \
                    and body.get("node_id") == node_id:
                notice_id = row["notice_id"]
                break
        if notice_id is None:
            with engine.transaction():
                row = engine.fetchone(
                    """INSERT INTO notices (task_id, recipient_role,
                                            notice_type, body, created_at)
                       VALUES (NULL, 'plane', 'spawn_unavailable', %s, %s)
                       RETURNING notice_id""",
                    (json.dumps({"harness": harness, "node_id": node_id,
                                 "message": message}), now_epoch()),
                )
                notice_id = row["notice_id"] if row else None
                record_audit(engine, "node", node_id or harness,
                             "spawn:unavailable", "system")
    return {"available": False, "harness": harness, "exec": None,
            "message": message, "notice_id": notice_id}


def resolve_spawn_cwd(engine: Engine, task_id: str, node_id: str | None = None) -> str:
    """The workdir for a spawned worker: the task's worktree under the
    project's repo (.worktree/<task_id>/, else .worktree/<short-slug>/),
    else the repo root. The repo comes from project_locations for this
    node (design §2.5: the repo location is per (project_id, node_id));
    without a location row for this node, WORKFLOW_PROJECT_ROOT, else the
    current directory."""
    repo = None
    if node_id is not None:
        row = engine.fetchone(
            """SELECT pl.repo FROM tasks t
               JOIN project_locations pl
                 ON pl.project_id = t.project_id AND pl.node_id = %s
               WHERE t.task_id = %s""",
            (node_id, task_id),
        )
    else:
        row = engine.fetchone(
            """SELECT pl.repo FROM tasks t
               JOIN project_locations pl ON pl.project_id = t.project_id
               WHERE t.task_id = %s ORDER BY pl.node_id LIMIT 1""",
            (task_id,),
        )
    if row is not None:
        repo = row.get("repo")
    repo = repo or os.environ.get("WORKFLOW_PROJECT_ROOT") or os.getcwd()
    for cand in (
        os.path.join(repo, ".worktree", task_id),
        os.path.join(repo, ".worktree", task_id.split("-", 3)[-1] if task_id.count("-") >= 3 else task_id),
    ):
        if os.path.isdir(cand):
            return cand
    return repo


def consume_spawn_notices(
    engine: Engine, harness: str, log_dir: str, node_id: str | None = None,
    adapter: Adapter | None = None, now: int | None = None,
) -> list[dict[str, Any]]:
    """One pass over the pending spawn notices for this node.

    Fail-fast / no zombies (2026-12-23, 1,492 retries in a day):
    - Missing harness exec (boot check): eligible spawn notices
      dead-letter immediately, zero retry, and a board-visible
      spawn_unavailable notice says manual boot is the path.
    - Target phase closed (task moved past the phase, terminal, or the
      review slot already recorded): the spawn is cancelled, never
      attempted.
    - Failed spawn: attempts++ with exponential backoff
      (spawn_next_retry_at; passes before it skip the notice), and
      dead-letter after SPAWN_MAX_ATTEMPTS (5) with a board-visible
      spawn_dead_letter notice to the plane.

    Node filter (design §2.5, item 5): a notice whose body carries
    target_node_id is consumed only by that node — other nodes leave it
    pending. A notice without a target node falls back to "projects whose
    repo it has": this node consumes it only when it holds a
    project_locations row for the task's project. With node_id None (no
    node identity — e.g. a manual CLI run) the filter is off and every
    pending notice is attempted, as before.

    `adapter`/`now` are injection points for tests; production passes
    neither. Returns one result per notice acted on (skipped-backoff
    notices report spawned=False, skipped='backoff').
    """
    from workflow_app.audit import record_audit

    use_actor("system")
    now = now_epoch() if now is None else now
    notices = engine.fetchall(
        """SELECT notice_id, task_id, body, spawn_attempts,
                  spawn_next_retry_at
           FROM notices
           WHERE notice_type = 'spawn' AND is_pending ORDER BY notice_id"""
    )
    results: list[dict[str, Any]] = []
    exec_check = None
    if adapter is None:
        exec_check = check_spawn_exec(engine, harness, node_id)
        adapter = get_adapter(harness)
    for notice in notices:
        body = parse_json(notice.get("body")) or {}
        if not isinstance(body, dict):
            body = {}
        target_node = body.get("target_node_id")
        if node_id is not None and target_node is not None and target_node != node_id:
            continue  # for another node — leave pending
        task_id = str(notice.get("task_id") or body.get("task_id") or "")
        if node_id is not None and target_node is None:
            # No target node: consume only when this node has the repo.
            task_row = engine.fetchone(
                "SELECT project_id FROM tasks WHERE task_id = %s", (task_id,)
            )
            has_repo = (
                task_row is not None
                and engine.fetchone(
                    """SELECT 1 AS ok FROM project_locations
                       WHERE project_id = %s AND node_id = %s""",
                    (task_row["project_id"], node_id),
                )
                is not None
            )
            if not has_repo:
                continue
        phase = str(body.get("phase") or "")
        role = str(body.get("role") or "worker")
        form_id = str(body.get("form_id") or "")
        form_version = int(body.get("form_version") or 0)
        review_id = body.get("review_id")

        def _finish(state: str, error: str, attempts: int) -> None:
            """Dead-letter / cancel: leave pending, board-visible."""
            body.update({"attempts": attempts, "last_error": error,
                         state: True})
            with engine.transaction():
                engine.execute(
                    """UPDATE notices SET is_pending = false, body = %s,
                           spawn_attempts = %s, spawn_next_retry_at = NULL,
                           spawn_dead_letter = %s, spawn_cancelled = %s
                       WHERE notice_id = %s""",
                    (json.dumps(body), attempts,
                     state == "dead_letter", state == "cancelled",
                     notice["notice_id"]),
                )
                if state == "dead_letter":
                    engine.execute(
                        """INSERT INTO notices (task_id, recipient_role,
                                                notice_type, body, created_at)
                           VALUES (%s, 'plane', 'spawn_dead_letter', %s, %s)""",
                        (task_id or None, json.dumps({
                            "task_id": task_id, "phase": phase, "role": role,
                            "review_id": review_id, "attempts": attempts,
                            "error": error,
                            "message": (
                                f"spawn dead-lettered after {attempts} "
                                f"attempt(s) for task {task_id} phase "
                                f"{phase}: {error} — manual boot is the path"),
                        }), now),
                    )
                record_audit(engine, "task", task_id,
                             f"spawn:{role}:{phase}:{state}", "app")
            results.append(
                {"notice_id": notice["notice_id"], "task_id": task_id,
                 "phase": phase, "spawned": False, "error": error,
                 state: True, "attempts": attempts}
            )

        attempts = int(notice.get("spawn_attempts") or body.get("attempts") or 0)
        if role == "reviewer":
            # Legacy spawn notice: no reviewer role to spawn, and a
            # retry can never fix that — dead-letter at once, by name.
            _finish("dead_letter", REVIEWER_ROLE_REFUSAL, attempts)
            continue
        # Cancel when the target phase has closed.
        task_row = engine.fetchone(
            """SELECT phase, status, form_id, form_version FROM tasks
               WHERE task_id = %s""", (task_id,)
        ) if task_id else None
        closed = None
        if task_row is not None:
            if task_row["status"] in ("DONE", "DELIVERED", "CANCEL"):
                closed = f"task is {task_row['status']} (terminal)"
            elif phase and task_row["phase"] != phase:
                # Closed = the task moved PAST the target phase in the
                # form's phase order. Spawning ahead of the pointer
                # (target phase still to come) is legitimate.
                form_row = engine.fetchone(
                    """SELECT phases FROM forms
                       WHERE form_id = %s AND form_version = %s""",
                    (task_row["form_id"], task_row["form_version"]),
                )
                names = [
                    entry.get("phase")
                    for entry in (parse_json(form_row.get("phases")) or [])
                    if isinstance(entry, dict)
                ] if form_row else []
                if phase in names and task_row["phase"] in names and \
                        names.index(task_row["phase"]) > names.index(phase):
                    closed = (
                        f"task moved to phase {task_row['phase']!r}; target "
                        f"phase {phase!r} is closed")
        if closed is None and review_id is not None:
            slot = engine.fetchone(
                "SELECT verdict FROM reviews WHERE review_id = %s",
                (review_id,),
            )
            if slot is not None and slot.get("verdict") is not None:
                closed = f"review slot {review_id} already recorded"
        if closed is not None:
            _finish("cancelled", f"spawn cancelled: {closed}", attempts)
            continue
        # Missing exec: zero retry.
        if exec_check is not None and not exec_check["available"]:
            _finish("dead_letter", exec_check["message"], attempts)
            continue
        # Backoff: not yet due.
        next_retry = notice.get("spawn_next_retry_at")
        if next_retry is not None and int(next_retry) > now:
            results.append(
                {"notice_id": notice["notice_id"], "task_id": task_id,
                 "phase": phase, "spawned": False, "skipped": "backoff",
                 "attempts": attempts, "next_retry_at": int(next_retry)}
            )
            continue
        try:
            cwd = resolve_spawn_cwd(engine, task_id, node_id)
            prompt = build_worker_prompt(
                role, task_id, phase, form_id, form_version,
                review_id=int(review_id) if review_id is not None else None)
            result = adapter.spawn(role, task_id, phase, prompt, cwd, log_dir)
            if result.pid:
                try:
                    os.kill(int(result.pid), 0)
                except OSError:
                    raise AdapterError(f"spawned child pid {result.pid} not alive; spawn not consumed")
            body.update({
                "pid": result.pid,
                "session_id": result.session_id,
                "harness": harness,
                "log_path": result.log_path,
            })
            with engine.transaction():
                engine.execute(
                    """UPDATE notices SET is_pending = false, body = %s,
                           spawn_next_retry_at = NULL
                       WHERE notice_id = %s""",
                    (json.dumps(body), notice["notice_id"]),
                )
                record_audit(engine, "task", task_id, f"spawn:{role}:{phase}:pid-{result.pid}", "app")
            results.append(
                {"notice_id": notice["notice_id"], "task_id": task_id, "phase": phase,
                 "spawned": True, "pid": result.pid, "session_id": result.session_id,
                 "log_path": result.log_path}
            )
        except Exception as exc:  # noqa: BLE001 — a failed spawn must not kill the loop
            attempts += 1
            if attempts >= SPAWN_MAX_ATTEMPTS:
                _finish("dead_letter", str(exc), attempts)
                continue
            retry_at = now + spawn_backoff_seconds(attempts)
            body.update({"attempts": attempts, "last_error": str(exc),
                         "next_retry_at": retry_at})
            with engine.transaction():
                engine.execute(
                    """UPDATE notices SET body = %s, spawn_attempts = %s,
                           spawn_next_retry_at = %s
                       WHERE notice_id = %s""",
                    (json.dumps(body), attempts, retry_at,
                     notice["notice_id"]),
                )
                record_audit(engine, "task", task_id,
                             f"spawn:{role}:{phase}:retry-{attempts}", "app")
            results.append(
                {"notice_id": notice["notice_id"], "task_id": task_id, "phase": phase,
                 "spawned": False, "error": str(exc), "attempts": attempts,
                 "next_retry_at": retry_at}
            )
    return results

