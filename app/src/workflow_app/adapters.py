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
from workflow_app.db import Engine, parse_json, use_actor
from workflow_app.roles import (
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
        self, session_id: str, prompt: str, cwd: str, log_dir: str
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


def _launch(command: list[str], cwd: str, log_path: Path) -> subprocess.Popen:
    """Start a detached agent process (new session, stdin closed, output to the log)."""
    launch_command = _resolve_launch_command(command)
    log_file = log_path.open("ab")
    try:
        options: dict[str, Any] = {
            "cwd": cwd,
            "stdin": subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if os.name == "nt":
            options["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
        else:
            options["start_new_session"] = True
        proc = subprocess.Popen(launch_command, **options)
    finally:
        log_file.close()
    return proc


def _resolve_launch_command(command: list[str]) -> list[str]:
    """Resolve Windows npm/shell shims into a directly spawnable command.

    CreateProcess does not execute .cmd/.bat or .ps1 files directly, and npm
    installs the harness CLIs as .cmd shims on Windows. POSIX commands pass
    through unchanged."""
    if os.name != "nt" or not command:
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
        proc = _launch(command, cwd, log)
        session_id = _wait_for_session(log, "thread_id")
        return SpawnResult(proc.pid, "codex", session_id, str(log), command)

    def rejoin(
        self, session_id: str, prompt: str, cwd: str, log_dir: str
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
        proc = _launch(command, cwd, log)
        return SpawnResult(proc.pid, "codex", session_id, str(log), command)


class ClaudeAdapter(Adapter):
    """Claude Code (claude --print). Built from the documented CLI form;
    NOT verifiable live here (no claude binary on this VM)."""

    harness = "claude"

    def _command(self, prompt: str, cwd: str) -> list[str]:
        return ["claude", "--print", "--output-format", "stream-json", prompt]

    def spawn(
        self, role: str, task_id: str, phase: str, prompt: str, cwd: str, log_dir: str
    ) -> SpawnResult:
        log = _log_path(log_dir, task_id, phase)
        command = self._command(prompt, cwd)
        proc = _launch(command, cwd, log)
        session_id = _wait_for_session(log, "session_id")
        return SpawnResult(proc.pid, "claude", session_id, str(log), command)

    def rejoin(
        self, session_id: str, prompt: str, cwd: str, log_dir: str
    ) -> SpawnResult:
        log = _log_path(log_dir, f"rejoin-{session_id[:8]}", "resume")
        command = [
            "claude",
            "--resume",
            session_id,
            "--print",
            "--output-format",
            "stream-json",
            prompt,
        ]
        proc = _launch(command, cwd, log)
        return SpawnResult(proc.pid, "claude", session_id, str(log), command)


def get_adapter(harness: str) -> Adapter:
    """The adapter for a harness name. A new harness is a new class + one line here."""
    for cls in (CodexAdapter, ClaudeAdapter):
        if cls.harness == harness:
            return cls()
    raise AdapterError(f"no spawn adapter for harness {harness!r} (known: codex, claude)")


def build_worker_prompt(
    role: str, task_id: str, phase: str, form_id: str, form_version: int
) -> str:
    """The spawn prompt: the minimal boot instruction + the assignment."""
    return (
        BOOT_INSTRUCTION
        + f"\n\nYour assignment: role {role}, task {task_id} (form {form_id}, "
        f"version {form_version}), phase {phase}. Call declare_role with that "
        f"role and task_id, claim the task's phase {phase!r} with the claim "
        "tool, then do the work for that phase through the MCP tools."
    )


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
    engine: Engine, harness: str, log_dir: str, node_id: str | None = None
) -> list[dict[str, Any]]:
    """One pass over the pending spawn notices: spawn each via the harness
    adapter, mark it consumed, record the pid. A failed spawn leaves the
    notice pending with the error recorded, so the next pass retries it.

    Node filter (design §2.5, item 5): a notice whose body carries
    target_node_id is consumed only by that node — other nodes leave it
    pending. A notice without a target node falls back to "projects whose
    repo it has": this node consumes it only when it holds a
    project_locations row for the task's project. With node_id None (no
    node identity — e.g. a manual CLI run) the filter is off and every
    pending notice is attempted, as before.

    The notice body is stored as TEXT JSON (design §3.1): it is read,
    merged in Python, and written back whole, in the same transaction.

    Returns the list of spawn results (one per notice attempted).
    """
    from workflow_app.audit import record_audit

    use_actor("system")
    notices = engine.fetchall(
        """SELECT notice_id, task_id, body FROM notices
           WHERE notice_type = 'spawn' AND is_pending ORDER BY notice_id"""
    )
    results: list[dict[str, Any]] = []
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
        try:
            cwd = resolve_spawn_cwd(engine, task_id, node_id)
            prompt = build_worker_prompt(role, task_id, phase, form_id, form_version)
            result = adapter.spawn(role, task_id, phase, prompt, cwd, log_dir)
            body.update({
                "pid": result.pid,
                "session_id": result.session_id,
                "harness": harness,
                "log_path": result.log_path,
            })
            with engine.transaction():
                engine.execute(
                    "UPDATE notices SET is_pending = false, body = %s WHERE notice_id = %s",
                    (json.dumps(body), notice["notice_id"]),
                )
                record_audit(engine, "task", task_id, f"spawn:{role}:{phase}:pid-{result.pid}", "app")
            results.append(
                {"notice_id": notice["notice_id"], "task_id": task_id, "phase": phase,
                 "spawned": True, "pid": result.pid, "session_id": result.session_id,
                 "log_path": result.log_path}
            )
        except Exception as exc:  # noqa: BLE001 — a failed spawn must not kill the loop
            attempts = int((body.get("attempts") or 0)) + 1
            body.update({"attempts": attempts, "last_error": str(exc)})
            with engine.transaction():
                engine.execute(
                    "UPDATE notices SET body = %s WHERE notice_id = %s",
                    (json.dumps(body), notice["notice_id"]),
                )
            results.append(
                {"notice_id": notice["notice_id"], "task_id": task_id, "phase": phase,
                 "spawned": False, "error": str(exc)}
            )
    return results



