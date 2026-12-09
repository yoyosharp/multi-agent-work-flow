"""The minimal bootstrap — the static local pieces that must exist before
the app (Phase 7, Layer 2 Q2 / Layer 6).

The bootstrap is static and local, per node and per harness:
  (a) MCP registration (Claude .mcp.json, Codex config.toml fragment);
  (b) a minimal boot instruction — the short local file that says only:
      connect via MCP, load the role instructions as a resource,
      declare_role, then work through tools — and if the connect fails, do
      nothing on cached state, start the plane-side watcher, tell the human;
  (c) the per-harness domain-guard hook adapter (it guards non-MCP calls
      too, and must exist before the app does).

The bootstrap must NOT do: no state reads, no claims, no transitions, no
form loading — all of those need the live app.

One source of truth: BOOT_INSTRUCTION below is the text. The shipped file
app/bootstrap/boot-instruction.md must match it (a test asserts this), and
`init` writes it to the node's run dir from this constant.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

BOOT_INSTRUCTION = (
    "You are a workflow agent. Connect to the workflow MCP server (named "
    "'workflow') and load your role instructions from it (resource "
    "workflow://instructions/<role>). Then call declare_role, and work "
    "through the MCP tools. If the connect fails: do nothing on cached "
    "state, start the plane-side watcher, tell the human."
)

# The shipped bootstrap files, relative to app/bootstrap/.
BOOTSTRAP_DIR = Path(__file__).resolve().parent.parent.parent / "bootstrap"


def bootstrap_files() -> list[Path]:
    """The shipped bootstrap files (relative to app/bootstrap/)."""
    if not BOOTSTRAP_DIR.is_dir():
        return []
    return sorted(p.relative_to(BOOTSTRAP_DIR) for p in BOOTSTRAP_DIR.rglob("*") if p.is_file())


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def installed_locations(harness: str, run_dir: str) -> dict[str, Path]:
    """Where each bootstrap file is installed on a node, per harness.

    Returns {shipped relative path: installed absolute path}. The Codex
    MCP fragment (codex/mcp-servers.toml) is not a standalone file — it is
    merged into ~/.codex/config.toml by install_bootstrap, so it is not
    listed here and drift-check does not cover it (the merged config.toml
    is user-owned).
    """
    home = Path.home()
    run = Path(run_dir)
    if harness == "claude":
        base = home / ".claude"
        return {
            "boot-instruction.md": run / "boot-instruction.md",
            "claude/mcp.json": base / "mcp.json",
            "hooks/domain-guard.sh": base / "hooks" / "domain-guard.sh",
            "hooks/wake-gate.sh": base / "hooks" / "wake-gate.sh",
        }
    if harness == "codex":
        base = home / ".codex"
        return {
            "boot-instruction.md": run / "boot-instruction.md",
            "codex/hooks.json": base / "hooks.json",
            "hooks/domain-guard-codex.sh": base / "hooks" / "domain-guard.sh",
        }
    raise ValueError(f"no bootstrap layout for harness {harness!r} (known: claude, codex)")


def install_bootstrap(harness: str, run_dir: str, mcp_command: str = "workflow-app") -> list[str]:
    """Install the bootstrap files for a harness, then merge the harness
    config (Claude settings.json hooks; Codex config.toml MCP server).
    Returns the installed paths + merge notes.

    The hook scripts are written executable. The merges only touch their
    own keys (the Claude hooks key; the Codex [mcp_servers.workflow]
    table); the rest of the user's config is preserved.
    """
    locations = installed_locations(harness, run_dir)
    installed: list[str] = []
    hooks_dir = str(Path.home() / (".claude" if harness == "claude" else ".codex") / "hooks")
    for rel, dest in locations.items():
        src = BOOTSTRAP_DIR / rel
        if not src.is_file():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        text = src.read_text(encoding="utf-8")
        text = text.replace("{{MCP_COMMAND}}", mcp_command).replace("{{HOOKS_DIR}}", hooks_dir)
        dest.write_text(text, encoding="utf-8")
        if dest.suffix == ".sh":
            dest.chmod(0o755)
        installed.append(str(dest))
    if harness == "claude":
        settings_path = str(Path.home() / ".claude" / "settings.json")
        merge_claude_settings(settings_path, hooks_dir)
        installed.append(f"merged hooks into {settings_path}")
    elif harness == "codex":
        config_path = Path.home() / ".codex" / "config.toml"
        fragment = (BOOTSTRAP_DIR / "codex" / "mcp-servers.toml").read_text(encoding="utf-8")
        fragment = fragment.replace("{{MCP_COMMAND}}", mcp_command)
        existing = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
        if "[mcp_servers.workflow]" not in existing:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with config_path.open("a", encoding="utf-8") as f:
                f.write("\n" + fragment)
            installed.append(f"appended [mcp_servers.workflow] to {config_path}")
        else:
            installed.append(f"[mcp_servers.workflow] already in {config_path}")
    return installed


def _hook_present(entries: list, script: str) -> bool:
    """True if a hook entry already calls the given script."""
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for hook in entry.get("hooks") or []:
            if isinstance(hook, dict) and script in str(hook.get("command", "")):
                return True
    return False


def merge_claude_settings(settings_path: str, hooks_dir: str) -> dict[str, Any]:
    """Merge the hook entries into an existing Claude settings.json (only
    the hooks key is touched; the rest is preserved). Returns the settings.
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
    if not _hook_present(pre_tool_use, "domain-guard.sh"):
        pre_tool_use.append(
            {
                "matcher": "Edit|Write|Read|Bash",
                "hooks": [{"type": "command", "command": f"{hooks_dir}/domain-guard.sh"}],
            }
        )
    user_prompt_submit = hooks.setdefault("UserPromptSubmit", [])
    if not _hook_present(user_prompt_submit, "wake-gate.sh"):
        user_prompt_submit.append(
            {"hooks": [{"type": "command", "command": f"{hooks_dir}/wake-gate.sh"}]}
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return settings


def drift_check(harness: str, run_dir: str) -> dict[str, Any]:
    """Compare the installed bootstrap files against the shipped copies
    (Layer 6 Q4 drift gate). Returns {drifted: [...], missing: [...], ok: N}.
    The known-good state is the shipped files in the app repo."""
    locations = installed_locations(harness, run_dir)
    drifted: list[str] = []
    missing: list[str] = []
    ok = 0
    for rel, dest in locations.items():
        src = BOOTSTRAP_DIR / rel
        if not src.is_file():
            continue
        if not dest.is_file():
            missing.append(str(dest))
            continue
        # The shipped file carries {{MCP_COMMAND}} / {{HOOKS_DIR}}; the
        # installed file has them substituted, so compare after substituting
        # the same values.
        hooks_dir = str(Path.home() / (".claude" if harness == "claude" else ".codex") / "hooks")
        shipped = (
            src.read_text(encoding="utf-8")
            .replace("{{MCP_COMMAND}}", "workflow-app")
            .replace("{{HOOKS_DIR}}", hooks_dir)
        )
        if dest.read_text(encoding="utf-8", errors="replace") != shipped:
            drifted.append(str(dest))
        else:
            ok += 1
    return {"drifted": drifted, "missing": missing, "ok": ok}
