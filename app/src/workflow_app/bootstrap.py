"""The minimal bootstrap — the static local pieces that must exist before
the app (Phase 7, Layer 2 Q2 / Layer 6).

PROJECT-SCOPED ONLY for the static resources (user decision 2026-12-09):
the hook scripts and the static skill (the minimal boot instruction) are
installed into the adopted project's directory, never into the user's home
(~/.claude, ~/.codex). There is no global install path and no fallback to
one: a piece with no project-scoped mechanism is REFUSED with a clear
message, not installed globally. This closes the known gap where the old
`init --harness claude` installed the domain-guard hook globally into
~/.claude/ and it fired for every Claude session on the machine.

The MCP registration is GLOBAL (user correction 2026-12-09): one workflow
MCP server serves all projects, so the harness registers it once, in the
harness's global config (Claude ``~/.claude.json`` ``mcpServers``; Codex
``~/.codex/config.toml`` ``[mcp_servers.workflow]``). The project-scoped
part is the guard/hooks (installed per-project into the repo dir, firing
only for that project). ``register_mcp_global`` does the global part;
``install_static_resources`` does the project-scoped part. Neither `init`
nor `install` registers the MCP server — that is a board Settings action.

The bootstrap is static and local, per project and per harness:
  (a) the per-harness domain-guard hook adapter (it guards non-MCP calls
      too, and must exist before the app does);
  (b) the wake-gate hook (Claude UserPromptSubmit);
  (c) the static skill / minimal boot instruction (``.workflow/
      boot-instruction.md`` in the project);
  (d) the declare-set entry points (Claude ``.claude/commands/`` and
      Codex repo skills ``.agents/skills/<name>/SKILL.md`` in the project).

The bootstrap must NOT do: no state reads, no claims, no transitions, no
form loading — all of those need the live app.

The normalization instruction (``bootstrap/normalization-instruction.md``)
is a versioned static resource shipped with the app, served into the
project by `migrate` when the data is not normalized yet — it is not
installed by `init` and is not in the static manifest.

One source of truth: BOOT_INSTRUCTION below is the text. The shipped file
app/bootstrap/boot-instruction.md must match it (a test asserts this).
The boot instruction is installed into the project by
install_static_resources (``.workflow/boot-instruction.md``); the app uses
the constant when it spawns a worker, and a human-launched agent reads
the project's copy itself.

Codex note: Codex loads a project .codex/config.toml only for trusted
projects. If the project is not trusted, Codex silently ignores the
project config, hooks, and rules — the install cannot check trust (it
lives in Codex's trust store), so the install says so in its notes and
the board shows it.
"""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from pathlib import Path
from typing import Any

BOOT_INSTRUCTION = (
    "You are a workflow agent. Connect to the workflow MCP server (named "
    "'workflow') and load your role instructions from it (resource "
    "workflow://instructions/<role>). Then call declare_role, and work "
    "through the MCP tools. If the connect fails: do nothing on cached "
    "state, start the plane-side watcher, tell the human. ON_STALE tasks "
    "are parked: on boot do not verify their detail; report them from "
    "the task list only (status, idle time, pending gate if any) until "
    "the human touches them again."
)

from workflow_app.static_manifest import BOOTSTRAP_DIR, app_binary_path, apply_static_files, home_dir

# The shipped bootstrap files, relative to app/bootstrap/. BOOTSTRAP_DIR is
# defined in static_manifest.py (re-exported here so existing imports keep
# working) to avoid a circular import: static_manifest owns the manifest,
# this module owns the install/merge.

# The only harnesses the board settings offers (user decision 2026-12-09).
HARNESSES = ("claude", "codex")


def bootstrap_files() -> list[Path]:
    """The shipped bootstrap files (relative to app/bootstrap/)."""
    if not BOOTSTRAP_DIR.is_dir():
        return []
    return sorted(p.relative_to(BOOTSTRAP_DIR) for p in BOOTSTRAP_DIR.rglob("*") if p.is_file())


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _project_dir(project_dir: str) -> Path:
    """Validate the project dir: it must exist and be a directory. The
    install writes into it, so a missing dir is a refusal, not a mkdir."""
    path = Path(project_dir)
    if not path.is_dir():
        raise ValueError(
            f"project directory {str(path)!r} does not exist — install into an "
            "existing project directory, never a fresh path"
        )
    return path


def installed_locations(harness: str, project_dir: str) -> dict[str, Path]:
    """Where each standalone bootstrap file is installed, per harness.

    Only standalone files are listed (the hook scripts and declare-set
    commands). The merged configs — Claude .claude/settings.json, Codex
    .codex/hooks.json — are not standalone files:
    install_static_resources merges the workflow entries into them, and
    drift_check verifies those entries are present. Everything returned
    here is under the project dir; nothing is ever installed under the
    user's home.
    """
    project = _project_dir(project_dir)
    if harness == "claude":
        hooks = project / ".claude" / "hooks"
        commands = project / ".claude" / "commands"
        return {
            "hooks/domain-guard.sh": hooks / "domain-guard.sh",
            "hooks/wake-gate.sh": hooks / "wake-gate.sh",
            "hooks/domain-guard.ps1": hooks / "domain-guard.ps1",
            "hooks/wake-gate.ps1": hooks / "wake-gate.ps1",
            "commands/control-plane.md": commands / "control-plane.md",
            "commands/worker.md": commands / "worker.md",
            "commands/reviewer.md": commands / "reviewer.md",
            "commands/grill.md": commands / "grill.md",
            "commands/helper.md": commands / "helper.md",
            "commands/shutdown.md": commands / "shutdown.md",
        }
    if harness == "codex":
        hooks = project / ".codex" / "hooks"
        skills = project / ".agents" / "skills"
        return {
            "hooks/domain-guard-codex.sh": hooks / "domain-guard.sh",
            "hooks/domain-guard-codex.ps1": hooks / "domain-guard.ps1",
            "codex/skills/control-plane/SKILL.md": skills / "control-plane" / "SKILL.md",
            "codex/skills/worker/SKILL.md": skills / "worker" / "SKILL.md",
            "codex/skills/reviewer/SKILL.md": skills / "reviewer" / "SKILL.md",
            "codex/skills/grill/SKILL.md": skills / "grill" / "SKILL.md",
            "codex/skills/helper/SKILL.md": skills / "helper" / "SKILL.md",
            "codex/skills/shutdown/SKILL.md": skills / "shutdown" / "SKILL.md",
        }
    raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")


def _hooks_dir(harness: str, project_dir: str) -> Path:
    return _project_dir(project_dir) / (".claude" if harness == "claude" else ".codex") / "hooks"


WORKFLOW_GITIGNORE_CONTENT = "*\n!.gitignore\n"


def ensure_workflow_gitignore(project_dir: str) -> str:
    """Write the self-ignoring ``.gitignore`` inside ``.workflow/`` — the
    folder git-ignores itself from the inside (everything in
    ``.workflow/`` is ignored, except the ``.gitignore`` file itself,
    which stays tracked). It is NOT an entry in the project's root
    ``.gitignore`` — that file is never created or modified here.

    Idempotent: a file already holding the two lines is left alone. A
    file with different contents is overwritten — the folder's ignore
    rules are the app's, not the user's. Best-effort: on any write
    failure the function returns a WARNING note instead of raising — the
    git-ignore is a convenience, not a gate — and the caller reports it.
    """
    gitignore = Path(project_dir) / ".workflow" / ".gitignore"
    try:
        if gitignore.is_file():
            try:
                existing = gitignore.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                existing = None
            if existing == WORKFLOW_GITIGNORE_CONTENT:
                return "already git-ignored: .workflow/.gitignore is in place"
        gitignore.parent.mkdir(parents=True, exist_ok=True)
        gitignore.write_text(WORKFLOW_GITIGNORE_CONTENT, encoding="utf-8")
        return "created .workflow/.gitignore (the folder ignores itself)"
    except OSError as exc:  # noqa: BLE001 — best-effort, reported not raised
        return (
            "WARNING: could not write .workflow/.gitignore "
            f"({exc}) — add the two lines (* and !.gitignore) by hand"
        )


def install_static_resources(harness: str, project_dir: str, mcp_command: str | None = None) -> list[str]:
    """Install the static resources for a harness, project-scoped: the hook
    scripts, declare-set commands, and the static skill (boot instruction)
    via the static manifest, plus the hook settings merges (Claude
    ``.claude/settings.json`` hooks; Codex ``.codex/hooks.json`` and the
    ``[features] hooks = true`` flag that enables the hook runtime).
    Returns the installed paths + merge notes.

    The hook scripts are written executable. The merges only touch their
    own keys; the rest of the project's config is preserved. Nothing is
    written outside the project dir, and no MCP registration is done here
    — the MCP server is registered globally (see register_mcp_global).
    A self-ignoring ``.gitignore`` is also written inside ``.workflow/``
    (best-effort — a failure is reported in the returned notes, not raised).
    """
    if harness not in HARNESSES:
        raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")
    project = _project_dir(project_dir)
    hooks_dir = _hooks_dir(harness, project_dir)
    report = apply_static_files(project, harness, mcp_command)
    installed: list[str] = list(report["installed"])
    installed.append(f"installed manifest: {report['manifest']}")
    if harness == "claude":
        merge_claude_settings(str(project / ".claude" / "settings.json"), str(hooks_dir))
        installed.append(f"merged hooks into {project / '.claude' / 'settings.json'}")
    elif harness == "codex":
        installed.append(merge_codex_features(project / ".codex" / "config.toml"))
        installed.append(merge_codex_hooks(project / ".codex" / "hooks.json", str(hooks_dir)))
        installed.append(
            "NOTE: Codex loads a project .codex/config.toml only for trusted "
            "projects — trust this project in Codex or the hooks are silently ignored."
        )
    installed.append(ensure_workflow_gitignore(str(project)))
    return installed


def _global_config_path(harness: str) -> Path:
    """The harness's global config file — the MCP registration lives here
    (once, for all projects). Claude: ~/.claude.json; Codex:
    ~/.codex/config.toml."""
    if harness == "claude":
        return home_dir() / ".claude.json"
    if harness == "codex":
        return home_dir() / ".codex" / "config.toml"
    raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")


def register_mcp_global(harness: str, mcp_command: str | None = None) -> str:
    """Register the workflow MCP server globally for a harness (once — one
    server serves all projects). Claude: merge ``mcpServers.workflow``
    into ``~/.claude.json``. Codex: append ``[mcp_servers.workflow]`` to
    ``~/.codex/config.toml``. Only the MCP entry is touched; the rest of
    the global config is preserved. Returns a note."""
    if harness not in HARNESSES:
        raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")
    mcp_command = mcp_command or app_binary_path()
    if harness == "claude":
        return merge_claude_mcp(_global_config_path("claude"), mcp_command)
    return merge_codex_mcp(_global_config_path("codex"), mcp_command)


def mcp_registration_present(harness: str) -> bool:
    """True when the workflow MCP server is registered globally for the harness."""
    if harness == "claude":
        try:
            data = json.loads(_global_config_path("claude").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and "workflow" in (data.get("mcpServers") or {})
    if harness == "codex":
        try:
            data = _parse_toml(_global_config_path("codex"))
        except ValueError:
            return False
        return "workflow" in (data.get("mcp_servers") or {})
    raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")


# The versioned normalization instruction (v7.0.1), shipped with the app.
NORMALIZATION_INSTRUCTION_FILE = BOOTSTRAP_DIR / "normalization-instruction.md"


def normalization_instruction_text(source_history_dir: str, normalized_dir: str) -> str:
    """The shipped normalization instruction with the source/output paths
    substituted (the `migrate` command fills them in when it serves it)."""
    text = NORMALIZATION_INSTRUCTION_FILE.read_text(encoding="utf-8")
    return text.replace("{{SOURCE_HISTORY_DIR}}", source_history_dir).replace(
        "{{NORMALIZED_HISTORY_DIR}}", normalized_dir
    )


def serve_normalization_instruction(project_dir: str, source_history_dir: str,
                                    normalized_dir: str) -> str:
    """Write the normalization instruction into the project dir
    (``.workflow/normalization-instruction.md``). Returns the path."""
    project = _project_dir(project_dir)
    dest = project / ".workflow" / "normalization-instruction.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        normalization_instruction_text(source_history_dir, normalized_dir), encoding="utf-8"
    )
    return str(dest)


def _hook_present(entries: list, script: str) -> bool:
    """True if a hook entry already calls the given script on any platform."""
    needle = script.lower()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for hook in entry.get("hooks") or []:
            if not isinstance(hook, dict):
                continue
            for key in ("command", "commandWindows"):
                if needle in str(hook.get(key, "")).lower():
                    return True
    return False


def _platform_script(base: str) -> str:
    """The hook script name selected for this OS (base is without suffix)."""
    return f"{base}.ps1" if os.name == "nt" else f"{base}.sh"


def _hook_command(hooks_dir: str, script: str) -> str:
    """The command string that invokes a hook script on this OS."""
    path = Path(hooks_dir) / script
    if script.lower().endswith(".ps1"):
        return f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{path}"'
    return f"{hooks_dir}/{script}"


def _prune_hook_platform(entries: list, stale_scripts: list[str], keep_script: str) -> None:
    """Drop obsolete opposite-platform workflow hooks, preserving user hooks.

    A hook that already carries the current-platform script in either field
    is kept as-is; only entries that reference our stale script and not the
    current one are removed."""
    keep = keep_script.lower()
    stale = [s.lower() for s in stale_scripts]
    kept: list = []
    for entry in entries:
        if not isinstance(entry, dict):
            kept.append(entry)
            continue
        hooks = entry.get("hooks") or []
        filtered = []
        for hook in hooks:
            if not isinstance(hook, dict):
                filtered.append(hook)
                continue
            text = (
                str(hook.get("command", "")) + " " + str(hook.get("commandWindows", ""))
            ).lower()
            if any(s in text for s in stale) and keep not in text:
                continue
            filtered.append(hook)
        if filtered:
            updated = dict(entry)
            updated["hooks"] = filtered
            kept.append(updated)
    entries[:] = kept


def merge_claude_mcp(mcp_path: Path, mcp_command: str | None = None) -> str:
    """Merge the workflow MCP server into a project .mcp.json (only the
    mcpServers.workflow entry is touched; other servers are preserved).
    Creates the file when none exists. Returns a note."""
    data: dict[str, Any] = {}
    if mcp_path.is_file():
        try:
            data = json.loads(mcp_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"cannot merge {mcp_path}: invalid JSON: {exc}")
        if not isinstance(data, dict):
            raise ValueError(f"cannot merge {mcp_path}: top level is not an object")
    mcp_command = mcp_command or app_binary_path()
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"cannot merge {mcp_path}: mcpServers is not an object")
    if servers.get("workflow") == {"command": mcp_command, "args": ["mcp"]}:
        return f"mcpServers.workflow already in {mcp_path}"
    servers["workflow"] = {"command": mcp_command, "args": ["mcp"]}
    mcp_path.parent.mkdir(parents=True, exist_ok=True)
    mcp_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"merged mcpServers.workflow into {mcp_path}"


def merge_claude_settings(settings_path: str, hooks_dir: str) -> dict[str, Any]:
    """Merge the hook entries into a Claude settings.json (only the hooks
    key is touched; the rest is preserved). Returns the settings.
    Creates a minimal settings file when none exists."""
    path = Path(settings_path)
    settings: dict[str, Any] = {}
    if path.is_file():
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, ValueError):
            settings = {}
        if not isinstance(settings, dict):
            settings = {}
    hooks = settings.setdefault("hooks", {})
    pre_tool_use = hooks.setdefault("PreToolUse", [])
    guard_script = _platform_script("domain-guard")
    stale_guard = "domain-guard.sh" if os.name == "nt" else "domain-guard.ps1"
    _prune_hook_platform(pre_tool_use, [stale_guard], guard_script)
    if not _hook_present(pre_tool_use, guard_script):
        pre_tool_use.append(
            {
                "matcher": "Edit|Write|Read|Bash",
                "hooks": [{
                    "type": "command",
                    "command": _hook_command(hooks_dir, guard_script),
                }],
            }
        )
    user_prompt_submit = hooks.setdefault("UserPromptSubmit", [])
    wake_script = _platform_script("wake-gate")
    stale_wake = "wake-gate.sh" if os.name == "nt" else "wake-gate.ps1"
    _prune_hook_platform(user_prompt_submit, [stale_wake], wake_script)
    if not _hook_present(user_prompt_submit, wake_script):
        user_prompt_submit.append(
            {"hooks": [{
                "type": "command",
                "command": _hook_command(hooks_dir, wake_script),
            }]}
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return settings


def _parse_toml(config_path: Path) -> dict[str, Any]:
    """Parse a TOML file (stdlib tomllib). {} when absent; ValueError on
    invalid TOML — a broken config is a refusal, never a clobber."""
    if not config_path.is_file():
        return {}
    try:
        return tomllib.loads(config_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"cannot merge {config_path}: invalid TOML: {exc}")


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def merge_codex_mcp(config_path: Path, mcp_command: str | None = None) -> str:
    """Merge ``[mcp_servers.workflow]`` into a Codex config file (only that
    table is touched; the rest is preserved). Used for the GLOBAL config
    (``~/.codex/config.toml``) — the MCP registration is global, never
    project-scoped. Creates the file when none exists. Returns a note."""
    mcp_command = mcp_command or app_binary_path()
    data = _parse_toml(config_path)
    servers = data.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        raise ValueError(f"cannot merge {config_path}: mcp_servers is not a table")
    text = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    if "workflow" in servers:
        existing = servers["workflow"]
        if isinstance(existing, dict) and existing.get("command") == mcp_command:
            return f"[mcp_servers.workflow] already in {config_path}"
        # A stale entry (e.g. the bare name): rewrite its command line in
        # place, preserving the rest of the file.
        lines = text.split("\n")
        in_table = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("["):
                in_table = stripped == "[mcp_servers.workflow]"
            elif in_table and stripped.startswith("command"):
                lines[i] = f"command = {_toml_string(mcp_command)}"
                text = "\n".join(lines)
                config_path.write_text(text, encoding="utf-8")
                return f"updated [mcp_servers.workflow] command in {config_path}"
        raise ValueError(
            f"cannot merge {config_path}: [mcp_servers.workflow] exists "
            "without a command line to update"
        )
    fragment = (BOOTSTRAP_DIR / "codex" / "mcp-servers.toml").read_text(encoding="utf-8")
    fragment = fragment.replace("{{MCP_COMMAND}}", _toml_string(mcp_command))
    text = (text.rstrip("\n") + "\n" + fragment) if text.strip() else fragment
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return f"appended [mcp_servers.workflow] to {config_path}"


def merge_codex_features(config_path: Path) -> str:
    """Set ``[features] hooks = true`` in a Codex config file (only that
    flag is touched; the rest is preserved). Used for the PROJECT config —
    the flag enables the hook runtime for the project's hooks. An
    explicitly false hooks flag is left alone and reported, not
    overridden. Creates the file when none exists. Returns a note."""
    data = _parse_toml(config_path)
    features = data.get("features") or {}
    if not isinstance(features, dict):
        raise ValueError(f"cannot merge {config_path}: features is not a table")
    text = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    if features.get("hooks") is True:
        return f"[features] hooks already true in {config_path}"
    if "hooks" in features:
        return (
            f"REFUSED: [features] hooks is explicitly {features['hooks']!r} in "
            f"{config_path} — set it true yourself to enable the guard hooks"
        )
    if "features" in data:
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if line.strip() == "[features]":
                lines.insert(i + 1, "hooks = true")
                break
        text = "\n".join(lines)
    else:
        text = (text.rstrip("\n") + "\n\n[features]\nhooks = true\n") if text.strip() else "[features]\nhooks = true\n"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return f"set [features] hooks = true in {config_path}"


def merge_codex_hooks(hooks_path: Path, hooks_dir: str) -> str:
    """Merge the domain-guard PreToolUse entry into a project
    .codex/hooks.json (only that entry is touched; other hooks are
    preserved). Creates the file when none exists. Returns a note."""
    data: dict[str, Any] = {}
    if hooks_path.is_file():
        try:
            data = json.loads(hooks_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"cannot merge {hooks_path}: invalid JSON: {exc}")
        if not isinstance(data, dict):
            raise ValueError(f"cannot merge {hooks_path}: top level is not an object")
    hooks = data.setdefault("hooks", {})
    pre_tool_use = hooks.setdefault("PreToolUse", [])
    guard_script = _platform_script("domain-guard")
    stale_guard = "domain-guard.sh" if os.name == "nt" else "domain-guard.ps1"
    _prune_hook_platform(pre_tool_use, [stale_guard], guard_script)
    if _hook_present(pre_tool_use, guard_script):
        return f"domain-guard hook already in {hooks_path}"
    command = _hook_command(hooks_dir, guard_script)
    if os.name == "nt":
        hook_entry: dict[str, Any] = {
            "command": command,
            "commandWindows": command,
            "timeout": 30,
            "type": "command",
        }
    else:
        hook_entry = {
            "command": command,
            "commandWindows": _hook_command(hooks_dir, "domain-guard.ps1"),
            "timeout": 30,
            "type": "command",
        }
    pre_tool_use.append(
        {"hooks": [hook_entry]}
    )
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"merged domain-guard hook into {hooks_path}"


def _merged_entries_present(harness: str, project: Path) -> list[str]:
    """The hook entries that must be present in the merged hook configs.
    Returns the ones that are missing (empty = all present). The MCP
    registration is global, not a project entry, so it is NOT checked here
    (see mcp_registration_present)."""
    missing: list[str] = []
    if harness == "claude":
        try:
            settings = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
            hooks = settings.get("hooks") or {}
            if not _hook_present(hooks.get("PreToolUse") or [], _platform_script("domain-guard")):
                missing.append(str(project / ".claude" / "settings.json") + " (PreToolUse domain-guard)")
            if not _hook_present(hooks.get("UserPromptSubmit") or [], _platform_script("wake-gate")):
                missing.append(str(project / ".claude" / "settings.json") + " (UserPromptSubmit wake-gate)")
        except (OSError, ValueError):
            missing.append(str(project / ".claude" / "settings.json") + " (hooks)")
    elif harness == "codex":
        try:
            hooks = json.loads((project / ".codex" / "hooks.json").read_text(encoding="utf-8"))
            if not _hook_present(
                (hooks.get("hooks") or {}).get("PreToolUse") or [],
                _platform_script("domain-guard"),
            ):
                missing.append(str(project / ".codex" / "hooks.json") + " (PreToolUse domain-guard)")
        except (OSError, ValueError):
            missing.append(str(project / ".codex" / "hooks.json") + " (PreToolUse domain-guard)")
    return missing


def drift_check(harness: str, project_dir: str) -> dict[str, Any]:
    """Compare the installed static files against the shipped manifest
    (Layer 6 Q4 drift gate), and verify the hook settings entries are
    present. Returns {drifted: [...], missing: [...], ok: N}. The
    known-good state is the shipped manifest. All paths are under the
    project dir. The MCP registration is global, so it is NOT checked
    here (see mcp_registration_present).

    missing = shipped files not present in the project + hook settings
    entries not present. drifted = shipped files present but with
    different content + stale files present that are not in the shipped
    manifest (the old path of a rename counts as drifted)."""
    from workflow_app.static_manifest import compute_diff, load_shipped_manifest, read_installed_manifest

    if harness not in HARNESSES:
        raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")
    project = _project_dir(project_dir)
    shipped = load_shipped_manifest()
    installed = read_installed_manifest(project)
    diff = compute_diff(installed, shipped, harness, project)
    drifted = [str(project / dest) for dest in diff["modified"]]
    drifted += [str(project / old) for old, _new in diff["renamed"]]
    drifted += [str(project / dest) for dest in diff["deleted"]]
    missing = [str(project / dest) for dest in diff["added"]]
    missing.extend(_merged_entries_present(harness, project))
    return {"drifted": drifted, "missing": missing, "ok": len(diff["ok"])}


def repair_static_files(harness: str, project_dir: str, mcp_command: str | None = None) -> dict[str, Any]:
    """The drift-check repair: apply the static manifest (add/delete/
    modify/rename the static files) and re-merge the hook settings
    entries. Returns the apply report. Used by `drift-check --repair`
    and by the post-v7 `migrate` (replace the static files)."""
    if harness not in HARNESSES:
        raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")
    project = _project_dir(project_dir)
    report = apply_static_files(project, harness, mcp_command)
    hooks_dir = _hooks_dir(harness, project_dir)
    if harness == "claude":
        merge_claude_settings(str(project / ".claude" / "settings.json"), str(hooks_dir))
    elif harness == "codex":
        merge_codex_features(project / ".codex" / "config.toml")
        merge_codex_hooks(project / ".codex" / "hooks.json", str(hooks_dir))
    return report


# ---------------------------------------------------------------------------
# Detection for the board (v7.0.4, design §5.5): guard/hook install status
# per project, and harness detection + MCP register status per node.
# ---------------------------------------------------------------------------

def guard_hook_installed(harness: str, project_dir: str) -> bool:
    """True only when the full harness install set is present in the repo:
    the hook scripts, the merged hook entries, the boot instruction, and
    the installed static manifest. Anything less is not installed."""
    project = Path(project_dir)
    if harness not in HARNESSES or not project.is_dir():
        return False
    try:
        scripts = installed_locations(harness, project_dir)
    except ValueError:
        return False
    if not all(path.is_file() for path in scripts.values()):
        return False
    if _merged_entries_present(harness, project):
        return False
    if harness == "codex":
        # The [features] hooks flag enables the Codex hook runtime.
        try:
            features = _parse_toml(project / ".codex" / "config.toml").get("features") or {}
        except ValueError:
            return False
        if not features.get("hooks"):
            return False
    return (
        (project / ".workflow" / "boot-instruction.md").is_file()
        and (project / ".workflow" / "static-manifest.json").is_file()
    )


def harness_detected(harness: str) -> bool:
    """A harness is detected on this node when its binary is on PATH or
    its global config is present (Claude ~/.claude.json, Codex
    ~/.codex/config.toml)."""
    import shutil

    if harness not in HARNESSES:
        raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")
    if shutil.which(harness):
        return True
    return _global_config_path(harness).is_file()


def mcp_registration_entry(harness: str) -> Any | None:
    """The registered workflow MCP entry for the harness (Claude
    mcpServers.workflow in ~/.claude.json, Codex mcp_servers.workflow in
    ~/.codex/config.toml), or None when not registered."""
    if harness == "claude":
        try:
            data = json.loads(_global_config_path("claude").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(data, dict):
            return (data.get("mcpServers") or {}).get("workflow")
        return None
    if harness == "codex":
        try:
            data = _parse_toml(_global_config_path("codex"))
        except ValueError:
            return None
        return (data.get("mcp_servers") or {}).get("workflow")
    raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")


# Pre-v7 (v6-era) surface markers in a project repo. Their presence after
# migration means an agent can still boot through the legacy path (live
# evidence 2026-12-17: a Codex plane booted v6 via AGENTS.md +
# .agents/skills, ran boot.ps1, and fought the v7 guard). Detection is a
# warning, never a block; removal is the migrating agent's job per the
# normalization instruction (move to .v6-attic after import verifies).
_V7_COMMANDS = {"control-plane.md", "worker.md", "reviewer.md", "grill.md",
                "helper.md", "shutdown.md"}
_V7_CODEX_SKILLS = {"control-plane", "worker", "reviewer", "grill", "helper", "shutdown"}


def detect_pre_v7_leftovers(project_dir: str | Path) -> list[str]:
    """Name the pre-v7 leftover markers present in a project dir."""
    project = Path(project_dir)
    found: list[str] = []
    skills = project / ".claude" / "skills"
    if skills.is_dir() and any(skills.iterdir()):
        found.append(".claude/skills/ (v6 workflow skills)")
    commands = project / ".claude" / "commands"
    if commands.is_dir():
        extras = sorted(p.name for p in commands.glob("*.md")
                        if p.name not in _V7_COMMANDS)
        if extras:
            found.append(".claude/commands/ extras: " + ", ".join(extras))
    if (project / ".claude" / "plane.lock").exists():
        found.append(".claude/plane.lock")
    if (project / ".history" / "plane.lock").exists():
        found.append(".history/plane.lock")
    for bak in sorted(project.glob(".claude/*.bak*")):
        found.append(f".claude/{bak.name} (settings backup)")
    if (project / "docs" / "workflow").is_dir():
        found.append("docs/workflow/ (v6 workflow docs)")
    for os_name in ("linux", "mac", "windows"):
        if (project / ".history" / "_bin" / os_name).is_dir():
            found.append(f".history/_bin/{os_name}/ (v6 scripts)")
    workflow_clone = project / ".workflow"
    if (workflow_clone / ".git").exists():
        found.append(".workflow/ (nested v6 template clone)")
    agents_skills = project / ".agents" / "skills"
    if agents_skills.is_dir():
        extras = sorted(p.name for p in agents_skills.iterdir()
                        if p.name not in _V7_CODEX_SKILLS)
        if extras:
            found.append(".agents/skills/ extras: " + ", ".join(extras))
    for pointer in ("CLAUDE.md", "AGENTS.md"):
        path = project / pointer
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            if "docs/workflow" in text or "_bin/" in text or "plane.lock" in text:
                found.append(f"{pointer} (v6 pointers — human edit)")
    return found


def leftover_warning(project_dir: str | Path) -> str | None:
    """One warning block naming detected leftovers, or None when clean."""
    found = detect_pre_v7_leftovers(project_dir)
    if not found:
        return None
    lines = ["pre-v7 leftovers detected in the project repo — an agent can "
             "still boot through the legacy v6 path until these are removed "
             "(move to .v6-attic/ after the import verifies, before the "
             "first v7 boot; see the normalization instruction):"]
    lines += [f"  - {item}" for item in found]
    lines.append("  - also check: watcher crontab / Task Scheduler poll entries")
    return "\n".join(lines)
