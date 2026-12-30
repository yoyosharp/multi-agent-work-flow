"""Domain guard — the guard policy served by the app (Phase 7, Layer 4).

Design: the guard RULES are hardcoded; the POLICY DATA (per-role write
domains, the helper allowlist, the destructive patterns, the kill-gate
blessed path) lives as rows in the guard_policy table, seeded by migration
and changed via migration only (human, Layer 4 Q2). Hooks call the app
(the guard_check CLI); the app enforces via MCP by only exposing permitted
operations. If the app is down, the hook must fail closed (deny).

Rules (v6 domain-guard.sh, translated to v7 — the v7 state is in the DB, so
the plane has no project file-write domain and the session-registry
carve-out does not apply):
  1. Secrets (every role, every tool): no Read/Edit/Write under ~/.ssh,
     ~/.aws, no *.pem, no path containing "secret"; no edits to the guard
     files (settings.json / hooks.json / hooks/* under the workflow dirs,
     project-root or home).
  2. Destructive shell (every role): no `rm -rf` / `rm -fr`, no force-push,
     no curl/wget except to localhost, no raw kill / pkill / killall.
  2b. Kill gate: the ONLY way to signal a process is the blessed
     .history/_bin/<platform>/server.sh <slug> stop, after live-pid
     verification (cmdline marker + cwd under the task worktree + LISTEN
     socket on the task port). A worker may stop only its own slug's
     server; the plane may stop any slug's; helper and scoper may not stop
     servers at all.
  3. Structural boundary (Edit/Write only; reads are not structurally
     blocked except rule 1): 0.scratch/ writable by every role for reports;
     plane — no project writes (its state is in the DB); worker — only its
     own worktree (.worktree/<slug>/); scoper — 0.scratch/ only;
     helper — denylist: everything except project
     files (workflow files explicitly allowed, incl. settings/hooks —
     helper is exempt from the rule-1 guard-files block; the universal
     secrets and destructive-shell rules still apply). Helper is
     human-declarable only: the role resolves only from a live
     human-bound agents row (bound_by='human', process identity checked),
     never from env or self-declaration.
     Out-of-repo paths are outside the workflow's jurisdiction: allow
     (rule 1 still applies).
  4b. Artifact files (worker, worktree): plan/brief/review/report-shaped
     .md outside src/test dirs is denied — artifacts are inline DB rows
     via submit_artifact, never worktree files (wiped at delivery).
  4. Claim-row domain (worker only, best effort): when the holding claim's
     resource tokens contain path tokens, a code write must sit under one
     of them. Free-text domains with no path tokens fall back to rule 3.

Role derivation (hook -> guard_check CLI): the agents table by pid +
harness -> env vars WORKFLOW_ROLE / WORKFLOW_SLUG -> cwd derivation (under
.worktree/<slug> -> worker, else plane) -> plane default (an unclaimed
session is a plane, never a helper or scoper). A non-helper row governs
only while its heartbeat is fresh (stale_after) — a reused pid does not
inherit a dead agent's role. A helper row governs only while human-bound
and process-live (roles.helper_binding_live); env WORKFLOW_ROLE=helper is
not honored.

Denials are logged to the audit trail when the DB is reachable (the caller
is already connected). A denial is a governance event, not a code path.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
from pathlib import Path
from typing import Any

from workflow_app.audit import record_audit
from workflow_app.config import STALE_AFTER
from workflow_app.db import Engine, now_epoch, parse_json
from workflow_app.roles import (
    AGENT_DECLARABLE_ROLES,
    REVIEWER_ROLE_REFUSAL,
    ROLES,
    _ladder_value,
    agent_live,
    find_agent_pid as _find_agent_pid_impl,
    helper_binding_live,
    is_agent_cmd,
    pid_alive,
    pid_holds_port as _pid_holds_port_impl,
    proc_cwd as _proc_cwd_impl,
    proc_cmdline,
)
from workflow_app.static_manifest import home_dir

# The guard policy row this engine reads (seeded by migration 0007).
POLICY_NAME = "domain-guard-v1"

# Tools the guard evaluates. Anything else is not a file/shell action and
# is not gated here (MCP tools are gated by the app itself).
GATED_TOOLS = ("Edit", "Write", "Read", "Bash")

# Kill words (POSIX + Windows), word-boundary matched so `skill` or
# `killjoy` do not trip.
_KILL_RE = re.compile(
    r"(?i)(^|[\s;|&(/])(kill|pkill|killall|taskkill(?:\.exe)?|Stop-Process)([\s;|&)]|$)"
)
_WIN_RECURSIVE_REMOVE_RE = re.compile(
    r"(?i)(^|[\s;|&(])(Remove-Item|ri)\b(?=[^\n]*-Recurse)(?=[^\n]*-Force)"
)
_WIN_RMDIR_RE = re.compile(r"(?i)(^|[\s;|&(])(rd|rmdir|del)\b[^\n]*/s\b")
_WIN_NETWORK_RE = re.compile(
    r"(?i)(^|[\s;|&(])(Invoke-WebRequest|iwr|Invoke-RestMethod|irm)([\s;|&)]|$)"
)


def load_policy(engine: Engine) -> dict[str, Any]:
    """The latest guard-policy row for POLICY_NAME, or raise if none is seeded."""
    row = engine.fetchone(
        """SELECT rule FROM guard_policy WHERE name = %s
           ORDER BY policy_id DESC LIMIT 1""",
        (POLICY_NAME,),
    )
    if row is None:
        raise ValueError(f"no guard policy {POLICY_NAME!r} seeded — run update")
    rule = parse_json(row.get("rule")) or {}
    if not isinstance(rule, dict):
        raise ValueError(f"guard policy {POLICY_NAME!r} is not a JSON object")
    return rule


def _norm(path: str, cwd: str) -> str:
    """Absolute, normalised path (relative paths resolve against cwd)."""
    p = path if os.path.isabs(path) else os.path.join(cwd, path)
    return os.path.normpath(os.path.abspath(p))


def _under(path: str, directory: str) -> bool:
    """True if path == directory or inside it."""
    if not path or not directory:
        return False
    try:
        candidate = os.path.normcase(os.path.abspath(path))
        root = os.path.normcase(os.path.abspath(directory))
        return candidate == root or os.path.commonpath([candidate, root]) == root
    except ValueError:
        return False


def _same_path(left: str, right: str) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def _expand_home(path: str, home: Path) -> str:
    value = str(path or "")
    if value == "~":
        return str(home)
    if value.startswith("~/") or value.startswith("~\\"):
        return str(home / value[2:])
    return value


def _command_words(command: str) -> list[str]:
    pattern = r'''"([^"]*)"|'([^']*)'|(\S+)'''
    return [quoted or single or plain for quoted, single, plain in re.findall(pattern, command or "")]


# The agent-cmd matcher and process identity live in roles.py (the helper
# binding lifecycle needs them there); these aliases keep the guard's
# historical names. The hook scripts carry the same matcher in shell; a
# test diffs the two.
_is_agent_cmd = is_agent_cmd
_proc_cmdline = proc_cmdline
_pid_alive = pid_alive


def _proc_cwd(pid: int) -> str:
    return _proc_cwd_impl(pid)


def find_agent_pid(start_pid: int | None = None) -> int | None:
    """Walk up from start_pid (default: this process) to the agent CLI
    process (is_agent_cmd). The hook scripts do the same walk in shell;
    this is the Python form for the CLIs."""
    return _find_agent_pid_impl(start_pid)


def resolve_role(
    engine: Engine,
    pid: int | None,
    harness: str | None,
    env_role: str | None = None,
    env_slug: str | None = None,
    cwd: str | None = None,
    project_root: str | None = None,
) -> tuple[str, str]:
    """Derive (role, slug) for a hook call.

    Precedence: the agents table by pid (+ harness) -> env vars
    WORKFLOW_ROLE / WORKFLOW_SLUG -> cwd derivation (under
    .worktree/<slug> -> worker, else plane) -> plane default.

    A helper row governs only while human-bound and process-live
    (exempt from heartbeat freshness). Any other row governs while its
    heartbeat is fresh or its live harness process still matches the
    recorded harness — pid reuse does not inherit a dead agent's role.
    Env WORKFLOW_ROLE=helper is not honored: helper is human-declarable
    only.
    """
    if pid is not None:
        if harness:
            rows = engine.fetchall(
                """SELECT role, task_id, pid, harness, bound_by,
                          process_start_time, last_heartbeat
                   FROM agents WHERE pid = %s AND harness = %s
                   ORDER BY last_heartbeat DESC""",
                (pid, harness),
            )
        else:
            rows = engine.fetchall(
                """SELECT role, task_id, pid, harness, bound_by,
                          process_start_time, last_heartbeat
                   FROM agents WHERE pid = %s
                   ORDER BY last_heartbeat DESC""",
                (pid,),
            )
        stale_after = _ladder_value(engine, "stale_after", STALE_AFTER)
        now = now_epoch()
        for row in rows:
            role = row.get("role")
            if role not in ROLES:
                continue
            if role == "helper":
                if row.get("bound_by") == "human" and helper_binding_live(row):
                    return "helper", str(row.get("task_id") or "")
                continue
            if agent_live(row, now=now, stale_after=stale_after):
                return str(role), str(row.get("task_id") or "")
    role = env_role or os.environ.get("WORKFLOW_ROLE") or os.environ.get("WF_ROLE") or ""
    slug = env_slug or os.environ.get("WORKFLOW_SLUG") or os.environ.get("WF_SLUG") or ""
    if role in AGENT_DECLARABLE_ROLES:
        return role, slug
    if cwd and project_root:
        wt = os.path.join(project_root, ".worktree")
        if _under(os.path.normpath(cwd), wt):
            rest = os.path.relpath(os.path.normpath(cwd), wt)
            return "worker", rest.split(os.sep)[0]
    return "plane", ""


def _short_slug(slug: str) -> str:
    """Strip the date prefix (YYYY-MM-DD-) from a task slug."""
    m = re.match(r"^\d{4}-\d{2}-\d{2}-(.+)$", slug)
    return m.group(1) if m else slug


def resolve_worktree(project_root: str, slug: str) -> str:
    """The worker's worktree dir (v6 resolution: exact full slug, short slug,
    short-suffix glob). Falls back to the nominal .worktree/<slug> path even
    when it does not exist yet — a write under it is what creates it."""
    base = os.path.join(project_root, ".worktree")
    exact = os.path.join(base, slug)
    if os.path.isdir(exact):
        return exact
    short = _short_slug(slug)
    short_path = os.path.join(base, short)
    if os.path.isdir(short_path):
        return short_path
    for cand in sorted(Path(base).glob(f"*-{short}")):
        if cand.is_dir():
            return str(cand)
    return exact


def _resolve_task_id(engine: Engine, task_id_or_slug: str) -> str | None:
    """The full task_id for a task id or a short slug (the worktree name may
    carry the short slug). Returns None if no task matches."""
    row = engine.fetchone("SELECT task_id FROM tasks WHERE task_id = %s", (task_id_or_slug,))
    if row is not None:
        return str(row["task_id"])
    row = engine.fetchone(
        "SELECT task_id FROM tasks WHERE task_id LIKE %s ORDER BY task_id DESC LIMIT 1",
        (f"%-{task_id_or_slug}",),
    )
    return str(row["task_id"]) if row is not None else None


def _normalize_claim_token(raw: object, worktree_names: set[str]) -> str | None:
    """Normalise one claim resource token to a worktree-relative path.

    Returns None when the token does not narrow the write domain: free
    text / ``task:<id>`` (no slash), or a token naming the worktree root
    itself. Hand-spelled worktree prefixes are stripped —
    ``.worktree/<slug>/src`` and ``<worktree-dir>/src`` both become
    ``src`` — because rule 4 compares against worktree-relative paths,
    so a prefixed token could otherwise never match and would deny
    every write in the worker's own worktree. Only this task's own
    worktree names are stripped; ``.worktree/<other-slug>/...`` stays
    unmatchable (another worktree is outside the domain anyway).
    """
    tok = str(raw).strip().replace("\\", "/")
    if "/" not in tok:
        return None
    tok = tok.rstrip("/")
    while tok.startswith("./"):
        tok = tok[2:].rstrip("/")
    names = {os.path.normcase(n) for n in worktree_names if n}
    parts = tok.split("/")
    if (
        len(parts) >= 2
        and os.path.normcase(parts[0]) == os.path.normcase(".worktree")
        and os.path.normcase(parts[1]) in names
    ):
        parts = parts[2:]
    elif os.path.normcase(parts[0]) in names:
        parts = parts[1:]
    tok = "/".join(parts).rstrip("/")
    while tok.startswith("./"):
        tok = tok[2:].rstrip("/")
    if not tok or tok == ".":
        return None
    return tok


def _holding_tokens(
    engine: Engine,
    task_id: str | None,
    worker_id: str | None,
    worktree: str | None = None,
    slug: str | None = None,
) -> list[str]:
    """Path tokens from the worker's holding claim on the task (rule 4),
    normalised to worktree-relative paths.

    Best effort: when the worker id is unknown, no tokens are returned and
    rule 4 does not apply (rule 3 only) — another worker's tokens must never
    widen this worker's domain.
    """
    if not task_id or not worker_id:
        return []
    full_task_id = _resolve_task_id(engine, task_id)
    if full_task_id is None:
        return []
    rows = engine.fetchall(
        """SELECT resource_tokens FROM claims WHERE task_id = %s AND worker_id = %s
           AND status = ANY(%s)""",
        (full_task_id, worker_id, ["DECLARED", "EXECUTING"]),
    )
    names = {slug or "", _short_slug(slug) if slug else ""}
    if worktree:
        names.add(os.path.basename(os.path.normpath(worktree)))
    tokens: list[str] = []
    for row in rows:
        for raw in parse_json(row.get("resource_tokens")) or []:
            tok = _normalize_claim_token(raw, names)
            if tok is not None:
                tokens.append(tok)
    return sorted(set(tokens))


# --- rule 2b: the kill gate -------------------------------------------------

def _cfg_val(path: str, key: str) -> str:
    """Parse one KEY=value line from a config file (never sourced — the file
    is worker-writable and must not execute inside the guard)."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    value = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(key + "="):
            value = line[len(key) + 1 :].strip().strip("\"'")
    return value


def _port_of_base(base: str) -> str:
    m = re.match(r"^.*://(?:localhost|127\.0\.0\.1):(\d+)", base or "")
    return m.group(1) if m else ""


def _pid_holds_port(pid: int, port: int) -> bool:
    """True if pid holds a LISTEN socket on the port (cross-platform)."""
    return _pid_holds_port_impl(pid, port)


def _verify_server_pid(pid: int, worktree: str, marker: str, port: str) -> str | None:
    """Verify the pid IS the task's server, against LIVE process properties.
    Returns None if verified, else the refusal reason. The pidfile's recorded
    fields are never trusted — only live process properties."""
    if not pid or pid <= 0:
        return f"pid {pid!r} is not a number"
    if not _pid_alive(pid):
        return f"pid {pid} is not alive"
    cmdline = _proc_cmdline(pid)
    if marker not in cmdline:
        return f"pid {pid} cmdline does not contain the server marker {marker!r}"
    cwd = _proc_cwd(pid)
    if os.path.isdir(worktree):
        if not _under(cwd, worktree):
            return f"pid {pid} cwd {cwd!r} is not under the task worktree {worktree}"
    if port:
        try:
            port_no = int(port)
        except ValueError:
            return f"port {port!r} is not a number"
        if not _pid_holds_port(pid, port_no):
            return f"pid {pid} does not hold a LISTEN socket on port {port}"
    return None


def _kill_gate(
    engine: Engine,
    policy: dict[str, Any],
    role: str,
    slug: str,
    command: str,
    project_root: str,
) -> tuple[bool, str]:
    """Rule 2b. Returns (allowed, reason). A server.sh/server.ps1 stop is
    gated, not denied outright; anything else with a kill word is denied."""
    if role in ("helper", "scoper"):
        return False, "helper/scoper may not stop servers — server lifecycle belongs to the plane"
    # Parse: <...server.sh|server.ps1> <slug> stop [extra...]
    words = _command_words(command)
    srv_idx = next(
        (i for i, w in enumerate(words)
         if os.path.basename(w.replace("\\", "/")).lower() in ("server.sh", "server.ps1")),
        None,
    )
    if srv_idx is None:
        return False, "raw process killing blocked — stop a server only via server.sh or server.ps1 stop"
    srv, rest = words[srv_idx], words[srv_idx + 1 :]
    blessed = (policy.get("kill_gate") or {}).get("blessed") or []
    srv_abs = _norm(srv, project_root)
    blessed_paths = [os.path.join(project_root, b) for b in blessed]
    # v7.0.4 Windows adaptation: the Windows mirror of the blessed server
    # script is always allowed at its fixed .history/_bin/windows path, even
    # when an existing DB row predates this platform entry.
    if srv.lower().endswith("server.ps1"):
        blessed_paths.append(os.path.join(project_root, ".history", "_bin", "windows", "server.ps1"))
    blessed_abs = {_norm(p, project_root) for p in blessed_paths}
    if not any(_same_path(srv_abs, p) for p in blessed_abs):
        return False, f"only a blessed server script path may stop a server (got: {srv})"
    tool_name = "server.ps1" if srv.lower().endswith("server.ps1") else "server.sh"
    if len(rest) < 2 or rest[1] != "stop":
        return False, f"{tool_name} usage: {tool_name} <slug> stop (got: {' '.join(rest) or '<none>'})"
    if len(rest) > 2:
        return False, f"{tool_name} stop takes no extra argument (no pid argument)"
    cslug = rest[0].strip("'\"")
    if role == "worker":
        if not slug:
            return False, "no task slug: cannot establish which server is yours"
        if cslug != slug and cslug != _short_slug(slug):
            return False, f"cannot stop another task's server (yours: {slug}, asked: {cslug})"
    worktree = resolve_worktree(project_root, cslug)
    # The pid: the task's server.pid (worktree first, then the v6-era task dir).
    pid = ""
    for cand in (
        os.path.join(worktree, "server.pid"),
        os.path.join(project_root, ".history", cslug, "server.pid"),
    ):
        pid = _cfg_val(cand, "pid")
        if pid:
            break
    if not pid:
        return False, f"no server pid recorded for {cslug!r} — nothing to stop"
    marker = _cfg_val(os.path.join(worktree, "mt-config.env"), "MT_SERVER_MATCH") or _cfg_val(
        os.path.join(project_root, ".history", "_bin", "api-config.env"), "MT_SERVER_MATCH"
    )
    if not marker or "<" in marker:
        return False, "MT_SERVER_MATCH is not configured — cannot verify the server pid"
    base = _cfg_val(os.path.join(worktree, "mt-config.env"), "MT_BASE") or _cfg_val(
        os.path.join(project_root, ".history", "_bin", "api-config.env"), "MT_BASE_DEFAULT"
    )
    port = _port_of_base(base)
    if not port:
        for cand in (
            os.path.join(worktree, "server.pid"),
            os.path.join(project_root, ".history", cslug, "server.pid"),
        ):
            port = _cfg_val(cand, "port")
            if port:
                break
    try:
        pid_no = int(pid)
    except ValueError:
        return False, f"server pid {pid!r} is not a number"
    reason = _verify_server_pid(pid_no, worktree, marker, port)
    if reason is not None:
        return False, f"server stop refused for {cslug!r}: {reason}"
    return True, f"server stop verified for {cslug!r} (pid {pid_no})"


# --- Bash write gating (heredoc / redirect hole) -----------------------------
#
# Bash writes to project files are gated exactly like Edit/Write: the
# write targets of redirects (>, >>, 2>, &>), heredocs feeding a
# redirect/tee (cat > file <<EOF), tee, sed -i, cp/mv/install
# destination, dd of=, and touch are parsed and run through the same
# rule-1 + rule-3/4 domain check. Heredoc bodies are data, not
# commands: lines between <<DELIM and DELIM are skipped. /dev/null and
# fd dups (2>&1) are not file writes.

_HEREDOC_RE = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
_REDIRECT_OPS = {">", ">>", "1>", "1>>", "2>", "2>>", "&>", "&>>", "<>"}
_NON_FILE_TARGETS = {
    "/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty",
    # PowerShell / cmd null sinks (2026-12-29 defect: Codex on Windows
    # runs PowerShell through this POSIX-shaped parser, so 2>$null was
    # read as a write to a file literally named $null).
    "$null", "nul",
}


def _is_non_file_target(target: str) -> bool:
    return target.lower() in _NON_FILE_TARGETS


_PS_HERESTRING_RE = re.compile(r"@(['\"])[ \t]*$")


def _mask_quoted_gt(line: str) -> str:
    """Replace ``>`` inside quoted strings with a placeholder.

    A quoted ``>`` is data (``Select-String -Pattern '>'``, regex
    patterns), never a redirect operator — but shlex with posix=True
    strips the quotes, so the bare ``>`` token looked like one. The
    placeholder keeps the token whole; write targets restore it.
    A quote only opens a string at a token boundary (start, blank,
    ``=``, ``(``, ``,``) so apostrophes inside words stay literal.
    """
    out, quote = [], None
    for i, ch in enumerate(line):
        if quote is not None:
            if ch == quote:
                quote = None
            out.append("\uFF1E" if ch == ">" else ch)
            continue
        if ch in ("'", '"') and (i == 0 or line[i - 1] in " \t=(,"):
            quote = ch
        out.append(ch)
    return "".join(out)


def _bash_command_lines(command: str) -> list[str]:
    """Command lines with heredoc / here-string bodies removed.

    Bodies are data, not commands: POSIX heredocs (<<DELIM .. DELIM)
    and PowerShell here-strings (@' .. '@, @" .. "@) are skipped, and
    quoted ``>`` characters are masked (see _mask_quoted_gt).
    """
    lines, delim, ps_close = [], None, None
    for line in (command or "").splitlines():
        if delim is not None:
            if line.strip() == delim:
                delim = None
            continue
        if ps_close is not None:
            if line.lstrip().startswith(ps_close):
                ps_close = None
            continue
        lines.append(_mask_quoted_gt(line))
        match = _HEREDOC_RE.search(line)
        if match and "<<<" not in line:
            delim = match.group(1)
            continue
        ps = _PS_HERESTRING_RE.search(line.rstrip())
        if ps:
            ps_close = ps.group(1) + "@"
    return lines


def _bash_write_targets(command: str) -> list[str]:
    """File paths a Bash command writes to (redirect/heredoc/tee/...)."""
    targets: list[str] = []
    for line in _bash_command_lines(command):
        try:
            posix = os.name != "nt"
            lexer = shlex.shlex(line, posix=posix, punctuation_chars=True)
            lexer.whitespace_split = True
            tokens = list(lexer)
            if not posix:
                tokens = [
                    token[1:-1]
                    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"')
                    else token
                    for token in tokens
                ]
        except ValueError:
            tokens = _command_words(line)
        # Normalise attached redirects shlex may keep glued (2>file).
        expanded: list[str] = []
        for token in tokens:
            match = re.match(r"^([0-9]*>>?|&>>?)(.+)$", token)
            if match and match.group(2) not in ("&1", "&2"):
                expanded += [match.group(1), match.group(2)]
            else:
                expanded.append(token)
        # shlex punctuation splits >> into two > tokens; rejoin.
        merged: list[str] = []
        for token in expanded:
            if token == ">" and merged and merged[-1] in (">", "1>", "2>", "&>"):
                merged[-1] += ">"
            else:
                merged.append(token)
        tokens = merged
        for i, token in enumerate(tokens):
            if token in _REDIRECT_OPS and i + 1 < len(tokens):
                target = tokens[i + 1]
                if not _is_non_file_target(target) and not target.startswith("&"):
                    targets.append(target)
            elif token.startswith("of=") and len(token) > 3:
                targets.append(token[3:])
        words = [t for t in tokens if t not in (";", "|", "&&", "||", "&")]
        if not words:
            continue
        # Segment-wise simple-command write forms.
        segments: list[list[str]] = [[]]
        for token in tokens:
            if token in (";", "|", "&&", "||", "&"):
                segments.append([])
            else:
                segments[-1].append(token)
        for segment in segments:
            plain = [t for t in segment if t not in _REDIRECT_OPS]
            if not plain:
                continue
            head = os.path.basename(plain[0].replace("\\", "/")).lower()
            args = [t for t in plain[1:] if not t.startswith("-")]
            if head == "tee":
                targets += args
            elif head == "sed" and any(
                t == "-i" or t.startswith("-i") for t in plain[1:]
            ) and args:
                targets.append(args[-1])
            elif head in ("cp", "mv", "install") and len(args) >= 2:
                targets.append(args[-1])
            elif head in ("touch", "mkdir"):
                targets += args
    # De-dupe, order kept; restore masked quoted > in real targets.
    return list(dict.fromkeys(t.replace("\uFF1E", ">") for t in targets))


# --- the engine -------------------------------------------------------------

def guard_check(
    engine: Engine,
    tool: str,
    path: str | None = None,
    command: str | None = None,
    cwd: str | None = None,
    project_root: str | None = None,
    role: str | None = None,
    slug: str | None = None,
    task_id: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Evaluate one tool call against the guard policy.

    Returns {"allowed": bool, "reason": str, "rule": str | None}. A denial is
    logged to the audit trail (the caller is already connected). Raises if
    the policy is not seeded — the CLI turns that into a deny (fail closed).
    """
    policy = load_policy(engine)
    cwd = cwd or os.getcwd()
    project_root = project_root or cwd
    role = role or "plane"
    slug = slug or ""
    if tool not in GATED_TOOLS:
        return {"allowed": True, "reason": f"tool {tool!r} is not gated", "rule": None}
    apath = _norm(path, cwd) if path else ""
    home = home_dir()

    def deny(rule: str, reason: str) -> dict[str, Any]:
        with engine.transaction():
            record_audit(engine, "guard", agent_id or role, f"deny:{rule}", agent_id or role)
        return {"allowed": False, "reason": reason, "rule": rule}

    # --- rule 1: secrets + self-protection -------------------------------
    secrets = policy.get("secrets") or {}

    def check_secrets(target_abs: str, display: str, writing: bool):
        """Rule-1 verdict for one path, or None when clean."""
        if not target_abs:
            return None
        for d in secrets.get("dirs") or []:
            if _under(target_abs, _norm(_expand_home(d, home), cwd)):
                return deny("rule-1", f"secret path blocked: {display}")
        for suffix in secrets.get("suffixes") or []:
            if target_abs.lower().endswith(str(suffix).lower()):
                return deny("rule-1", f"secret path blocked: {display}")
        for frag in secrets.get("basename_contains") or []:
            if str(frag).lower() in os.path.basename(target_abs).lower():
                return deny("rule-1", f"secret path blocked: {display}")
        # Guard files (settings/hooks): protected from every role except
        # helper — touching workflow files is the helper's job. The
        # secrets dirs/suffixes above still apply to helper.
        if writing and role != "helper":
            for gf in secrets.get("guard_files") or []:
                gf_abs = _norm(os.path.join(project_root, gf), cwd)
                gf_home = (
                    _norm(_expand_home(gf, home), cwd)
                    if str(gf).startswith("~")
                    else _norm(os.path.join(home, gf), cwd)
                )
                if _same_path(target_abs, gf_abs) or _same_path(target_abs, gf_home) or _under(target_abs, gf_abs) or _under(target_abs, gf_home):
                    return deny("rule-1", f"workflow guard files are not editable by agents: {display}")
        return None

    if role not in ROLES:
        # No reviewer domain (review is the plane's review-subagent) and
        # no fall-through allow for an unknown role: fail closed.
        if role == "reviewer":
            return deny("rule-3", REVIEWER_ROLE_REFUSAL)
        return deny("rule-3", f"unknown role {role!r} — no write domain (expected one of {', '.join(ROLES)})")

    verdict = check_secrets(apath, str(path), tool in ("Edit", "Write"))
    if verdict is not None:
        return verdict

    # --- rule 2 / 2b: destructive shell ----------------------------------
    if tool == "Bash" and command:
        destructive = policy.get("destructive") or {}
        for sub in destructive.get("substrings") or []:
            if sub in command:
                return deny("rule-2", f"destructive command blocked: {sub}")
        for pattern in (_WIN_RECURSIVE_REMOVE_RE, _WIN_RMDIR_RE):
            if pattern.search(command):
                return deny("rule-2", "destructive recursive delete blocked")
        for net in destructive.get("network_tools") or []:
            if re.search(rf"(?i)(^|[\s;|&]){re.escape(net)}(?:\.exe)?[\s]", command):
                hosts = destructive.get("network_allow_hosts") or []
                if not any(str(h).lower() in command.lower() for h in hosts):
                    return deny("rule-2", f"network fetch blocked: {net} only to localhost")
        if _WIN_NETWORK_RE.search(command):
            hosts = destructive.get("network_allow_hosts") or []
            if not any(str(h).lower() in command.lower() for h in hosts):
                return deny("rule-2", "network fetch blocked: PowerShell web cmdlets only to localhost")
        server_stop = bool(
            re.search(r"(?i)server\.(?:sh|ps1)\b", command)
            and re.search(r"(?i)\bstop\b", command)
        )
        if _KILL_RE.search(command):
            return deny(
                "rule-2b",
                "raw process killing blocked — stop a server only via server.sh or server.ps1 stop",
            )
        if server_stop:
            allowed, reason = _kill_gate(engine, policy, role, slug, command, project_root)
            if not allowed:
                return deny("rule-2b", reason)

    # --- rules 3 + 4: structural boundary + claim-row domain ------------
    # One write-domain check shared by Edit/Write and Bash write
    # targets (redirect/heredoc/tee/...): same domain, same refusal.
    def check_write(target_abs: str, display: str) -> dict[str, Any]:
        if not target_abs:
            return {"allowed": True, "reason": "no path to check", "rule": None}
        # Out-of-repo paths are outside the workflow's jurisdiction.
        if not _under(target_abs, os.path.normpath(project_root)):
            return {"allowed": True, "reason": "out-of-repo path", "rule": None}
        scratch = (policy.get("scratch") or "0.scratch").strip("/")
        if _under(target_abs, os.path.join(project_root, scratch)):
            return {"allowed": True, "reason": "0.scratch/ reports", "rule": None}
        if role == "worker":
            if not slug:
                return deny("rule-3", "no task slug: run declare-role worker <slug> or run from the task worktree")
            worktree = resolve_worktree(project_root, slug)
            if _under(target_abs, worktree):
                # Rule 4b: artifact-shaped .md in the worktree (outside
                # src/test) is a workaround file — denied by name.
                rel_parts = os.path.relpath(target_abs, worktree).replace("\\", "/").split("/")
                base = rel_parts[-1].lower()
                if base.endswith(".md") and not (
                    {"src", "test", "tests"} & {s.lower() for s in rel_parts[:-1]}
                ) and any(k in base for k in (
                    "plan", "brief", "review", "report", "intake",
                    "evidence", "manual-test", "process", "business-flow",
                )):
                    return deny(
                        "rule-4b",
                        f"artifact file in worktree blocked: {display} — "
                        "artifacts are inline DB rows, never worktree files "
                        "(wiped at delivery). Legal route: "
                        "submit_artifact(task_id='<task>', name='<artifact>', "
                        "content_ref='# <title>\\n<full document text>', "
                        "agent_id='<your agent_id>'); scratch notes go to "
                        "0.scratch/")

                # Rule 4: the holding claim's path tokens, best effort.
                tokens = _holding_tokens(
                    engine, task_id or slug, agent_id, worktree=worktree, slug=slug
                )
                if tokens:
                    rel = os.path.relpath(target_abs, worktree).replace("\\", "/").rstrip("/")
                    normalized_tokens = [
                        t.replace("\\", "/").rstrip("/") for t in tokens
                    ]
                    if not any(
                        rel == t or rel.startswith(t + "/")
                        for t in normalized_tokens
                    ):
                        return deny("rule-4", f"outside the claim-row write domain ({', '.join(tokens)}): {display}")
                return {"allowed": True, "reason": "own worktree", "rule": None}
            return deny("rule-3", f"outside your write domain (worktree {worktree}): {display}")
        if role == "plane":
            return deny("rule-3", f"plane may write only under 0.scratch/ (its state is in the DB): {display}")
        if role == "scoper":
            return deny("rule-3", f"scoper may write only under 0.scratch/ (its intake goes through the app): {display}")
        if role == "helper":
            # Denylist: everything except project files. Workflow-owned
            # paths and files are allowed (settings/hooks included — see
            # the rule-1 exemption); anything else in the repo is a
            # project file and denied.
            workflow_paths = policy.get("helper_workflow_paths") or [
                ".workflow/", ".history/", ".claude/", ".codex/", ".agent/",
                ".agents/", "0.scratch/", "docs/workflow/",
            ]
            for entry in workflow_paths:
                if _under(target_abs, os.path.join(project_root, entry.strip("/\\"))):
                    return {"allowed": True, "reason": f"helper workflow path: {entry}", "rule": None}
            for pattern in policy.get("helper_files") or ["MEMORY.md", "*.local.json"]:
                if fnmatch.fnmatch(os.path.basename(target_abs), pattern):
                    return {"allowed": True, "reason": f"helper workflow file: {pattern}", "rule": None}
            return deny(
                "rule-3",
                "helper may write workflow files only (.workflow/, .history/, "
                ".claude/, .codex/, .agent/, .agents/, 0.scratch/, "
                "docs/workflow/, MEMORY.md, *.local.json) — project files "
                "are denied: " + str(display),
            )
        return {"allowed": True, "reason": "allowed", "rule": None}

    if tool in ("Edit", "Write"):
        return check_write(apath, str(path))
    if tool == "Bash" and command:
        for target in _bash_write_targets(command):
            target_abs = _norm(_expand_home(target, home), cwd)
            verdict = check_secrets(target_abs, target, writing=True)
            if verdict is not None:
                return verdict
            verdict = check_write(target_abs, target)
            if not verdict["allowed"]:
                return verdict
    return {"allowed": True, "reason": "allowed", "rule": None}
