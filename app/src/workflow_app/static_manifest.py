"""The static manifest — the shipped static files and the installed record (v7.0.1).

The app ships a manifest file (``app/static-manifest.json``) listing the
current version's static files (paths + sha256). The project records which
version's static files it has as an installed manifest in the project dir
(``.workflow/static-manifest.json``). The replace mechanism reads the
installed manifest and the current manifest, computes the diff
(add/delete/modify/rename), and applies it to the project dir.

The manifest covers the standalone static files ``init`` installs into a
project: the hook scripts, the static skill (the minimal boot
instruction), Claude's declare-set commands (``.claude/commands/``), and
Codex's declare-set skills (``.agents/skills/*/SKILL.md`` — control-plane,
worker, reviewer, grill, helper, shutdown). The merged configs (the hook settings in
``.claude/settings.json`` / ``.codex/hooks.json``) are not standalone files
— the merge functions in ``bootstrap.py`` handle them, and the drift check
verifies them. The MCP registration is global, not a static file, so it is
not in the manifest.

The hook scripts carry ``{{APP_COMMAND}}`` / ``{{HOOKS_DIR}}`` placeholders
that are substituted on install (the same substitution the drift check
uses). ``{{APP_COMMAND}}`` is the absolute path of the running app binary,
so the hooks never depend on PATH (v7.0.4 fix: a malformed PATH once made
the fail-closed guard deny every tool call). The manifest's ``sha256`` is
of the shipped file (placeholders intact); the diff compares the installed
file against the shipped file after substitution, so a substituted install
is not reported as drifted.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from workflow_app import __version__

# The shipped bootstrap tree (the static resources). Defined here (not
# imported from bootstrap.py) so bootstrap.py can import this module
# without a cycle; bootstrap.py re-exports it.
BOOTSTRAP_DIR = Path(__file__).resolve().parent.parent.parent / "bootstrap"

# The shipped manifest, next to the bootstrap tree.
SHIPPED_MANIFEST_PATH = BOOTSTRAP_DIR.parent / "static-manifest.json"

# The installed manifest, in the project dir.
INSTALLED_MANIFEST_NAME = ".workflow/static-manifest.json"

# The static files, as (src relative to the bootstrap tree, dest relative
# to the project dir, harness). "both" means every harness gets it. The
# declare-set entry points are installed project-scoped for both harnesses:
# Claude commands under .claude/commands/, Codex repo-scoped skills under
# .agents/skills/<name>/SKILL.md.
STATIC_FILES: tuple[tuple[str, str, str], ...] = (
    ("hooks/domain-guard.sh", ".claude/hooks/domain-guard.sh", "claude"),
    ("hooks/wake-gate.sh", ".claude/hooks/wake-gate.sh", "claude"),
    ("hooks/domain-guard-codex.sh", ".codex/hooks/domain-guard.sh", "codex"),
    ("hooks/domain-guard.ps1", ".claude/hooks/domain-guard.ps1", "claude"),
    ("hooks/wake-gate.ps1", ".claude/hooks/wake-gate.ps1", "claude"),
    ("hooks/domain-guard-codex.ps1", ".codex/hooks/domain-guard.ps1", "codex"),
    ("boot-instruction.md", ".workflow/boot-instruction.md", "both"),
    ("commands/control-plane.md", ".claude/commands/control-plane.md", "claude"),
    ("commands/worker.md", ".claude/commands/worker.md", "claude"),
    ("commands/reviewer.md", ".claude/commands/reviewer.md", "claude"),
    ("commands/grill.md", ".claude/commands/grill.md", "claude"),
    ("commands/helper.md", ".claude/commands/helper.md", "claude"),
    ("commands/shutdown.md", ".claude/commands/shutdown.md", "claude"),
    ("codex/skills/control-plane/SKILL.md", ".agents/skills/control-plane/SKILL.md", "codex"),
    ("codex/skills/worker/SKILL.md", ".agents/skills/worker/SKILL.md", "codex"),
    ("codex/skills/reviewer/SKILL.md", ".agents/skills/reviewer/SKILL.md", "codex"),
    ("codex/skills/grill/SKILL.md", ".agents/skills/grill/SKILL.md", "codex"),
    ("codex/skills/helper/SKILL.md", ".agents/skills/helper/SKILL.md", "codex"),
    ("codex/skills/shutdown/SKILL.md", ".agents/skills/shutdown/SKILL.md", "codex"),
)


def app_binary_path() -> str:
    """The absolute path of the running app binary (the workflow-app entry
    point next to the interpreter). MCP registration and the installed
    hooks record this path so neither depends on PATH. Falls back to a
    PATH lookup, then the bare name, when the sibling binary is absent
    (e.g. running from a source tree without an install)."""
    name = "workflow-app.exe" if os.name == "nt" else "workflow-app"
    unresolved = Path(os.path.abspath(sys.executable))
    resolved = unresolved.resolve()
    interpreter_dirs = [unresolved.parent]
    if resolved.parent != unresolved.parent:
        interpreter_dirs.append(resolved.parent)
    candidates: list[Path] = []
    for interpreter_dir in interpreter_dirs:
        candidates.append(interpreter_dir / name)
        if os.name == "nt":
            candidates.append(interpreter_dir / "Scripts" / name)
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    found = shutil.which("workflow-app")
    if found:
        return str(Path(found).resolve())
    if os.name == "nt":
        # Source-tree fallback: run from the repo without a pip console
        # script. The launcher is an absolute command path, so MCP/hook
        # registration never depends on PATH.
        launcher = Path(__file__).resolve().parent.parent.parent / "workflow-app.cmd"
        if launcher.is_file():
            return str(launcher.resolve())
    return "workflow-app"


def home_dir() -> Path:
    """The user home directory, honoring HOME before the Windows profile.

    ``Path.home()`` ignores HOME on Windows and reads USERPROFILE, which
    makes test homes and POSIX-style tool configs disagree. Prefer HOME when
    set, then USERPROFILE, then pathlib's native fallback."""
    for key in ("HOME", "USERPROFILE"):
        value = os.environ.get(key)
        if value:
            return Path(value)
    return Path.home()


def _static_text(path: Path) -> str:
    """Read a shipped static file with platform-independent LF endings."""
    return path.read_text(encoding="utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _substitute(text: str, mcp_command: str, hooks_dir: Path) -> str:
    ps_command = "'" + mcp_command.replace("'", "''") + "'"
    return (
        text.replace("{{APP_COMMAND}}", mcp_command)
        .replace("{{MCP_COMMAND}}", mcp_command)
        .replace("{{PS_APP_COMMAND}}", ps_command)
        .replace("{{HOOKS_DIR}}", str(hooks_dir))
    )


def build_shipped_manifest() -> dict[str, Any]:
    """Compute the shipped manifest from the bootstrap tree (the source of
    truth for the file list and hashes). The shipped file must match this
    (a test asserts it), so the manifest cannot drift from the tree."""
    files: list[dict[str, str]] = []
    for src, dest, harness in STATIC_FILES:
        path = BOOTSTRAP_DIR / src
        if not path.is_file():
            raise FileNotFoundError(f"static file missing from the bootstrap tree: {path}")
        files.append(
            {"src": src, "dest": dest, "harness": harness,
             "sha256": _sha256(_static_text(path).encode("utf-8"))}
        )
    return {"app_version": __version__, "files": files}


def load_shipped_manifest() -> dict[str, Any]:
    """Read the shipped manifest file. Raises when it is missing or
    invalid — a missing manifest is a broken install, not a fallback."""
    if not SHIPPED_MANIFEST_PATH.is_file():
        raise FileNotFoundError(f"shipped static manifest is missing: {SHIPPED_MANIFEST_PATH}")
    try:
        manifest = json.loads(SHIPPED_MANIFEST_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"shipped static manifest is not valid JSON: {exc}") from exc
    if manifest.get("app_version") != __version__:
        raise ValueError(
            f"shipped static manifest is for version {manifest.get('app_version')!r}, "
            f"not the app version {__version__!r} — regenerate it"
        )
    if not isinstance(manifest.get("files"), list):
        raise ValueError("shipped static manifest has no 'files' list")
    return manifest


def installed_manifest_path(project_dir: str | Path) -> Path:
    return Path(project_dir) / INSTALLED_MANIFEST_NAME


def read_installed_manifest(project_dir: str | Path) -> dict[str, Any] | None:
    """The installed manifest for a project (None when the project was
    adopted before the manifest existed, or the file is missing). A
    corrupt installed manifest is an error — never silently re-install
    over an unreadable record."""
    path = installed_manifest_path(project_dir)
    if not path.is_file():
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"installed static manifest is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise ValueError(f"installed static manifest is malformed: {path}")
    return manifest


def _hooks_dir(harness: str, project_dir: str | Path) -> Path:
    return Path(project_dir) / (".claude" if harness == "claude" else ".codex") / "hooks"


def _expected_hash(entry: dict[str, str], harness: str, project_dir: str | Path,
                   mcp_command: str) -> str:
    """The hash the installed file should have: the shipped file after the
    install substitution. Files with no placeholders hash identically."""
    src = BOOTSTRAP_DIR / entry["src"]
    text = _static_text(src)
    return _sha256(_substitute(text, mcp_command, _hooks_dir(harness, project_dir)).encode("utf-8"))


def compute_diff(installed: dict[str, Any] | None, shipped: dict[str, Any],
                 harness: str, project_dir: str | Path,
                 mcp_command: str | None = None) -> dict[str, Any]:
    """Diff the installed manifest against the shipped manifest for one
    harness. Returns {added, deleted, modified, renamed, ok}, each a list
    of dest paths (renamed is a list of [old, new] pairs).

    A rename is a deleted dest and an added dest with the same expected
    content hash — the content moved, it was not deleted and re-created.
    When there is no installed manifest, everything shipped is "added"
    and nothing is deleted (the safe fallback: the replace installs the
    current files and never deletes a file it cannot attribute)."""
    mcp_command = mcp_command or app_binary_path()
    shipped_by_dest: dict[str, dict[str, str]] = {}
    for entry in shipped["files"]:
        if entry["harness"] in (harness, "both"):
            shipped_by_dest[entry["dest"]] = entry
    installed_by_dest: dict[str, dict[str, str]] = {}
    if installed is not None:
        for entry in installed["files"]:
            if entry.get("harness") in (harness, "both"):
                installed_by_dest[entry["dest"]] = entry
    added: list[str] = []
    modified: list[str] = []
    ok: list[str] = []
    for dest, entry in shipped_by_dest.items():
        expected = _expected_hash(entry, harness, project_dir, mcp_command)
        target = Path(project_dir) / dest
        if dest not in installed_by_dest:
            added.append(dest)
        elif not target.is_file():
            # Recorded but missing on disk — re-install it.
            added.append(dest)
        elif _sha256(target.read_bytes()) != expected:
            # The file on disk differs from the shipped file: either the
            # shipped file changed between versions, or the installed file
            # was edited (drift). Either way it is re-written.
            modified.append(dest)
        else:
            ok.append(dest)
    # A stale file (in the installed manifest, not in the shipped one) is
    # only drift when it is still on disk — an already-removed file is
    # nothing to clean up.
    deleted = [
        dest for dest in installed_by_dest
        if dest not in shipped_by_dest and (Path(project_dir) / dest).is_file()
    ]
    # Renames: a deleted dest whose installed hash equals an added dest's
    # expected hash is the same content at a new path.
    renamed: list[list[str]] = []
    remaining_added = list(added)
    remaining_deleted = list(deleted)
    for old in list(deleted):
        old_hash = installed_by_dest[old].get("sha256")
        for new in list(added):
            if _expected_hash(shipped_by_dest[new], harness, project_dir, mcp_command) == old_hash:
                renamed.append([old, new])
                remaining_added.remove(new)
                remaining_deleted.remove(old)
                break
    return {
        "added": remaining_added,
        "deleted": remaining_deleted,
        "modified": modified,
        "renamed": renamed,
        "ok": ok,
    }


def _installed_entry(dest: str, harness: str, project_dir: str | Path) -> dict[str, str]:
    """The installed-manifest entry for a dest: the hash of the file as
    installed (after substitution)."""
    path = Path(project_dir) / dest
    return {"dest": dest, "harness": harness, "sha256": _sha256(path.read_bytes())}


def apply_static_files(project_dir: str | Path, harness: str,
                       mcp_command: str | None = None) -> dict[str, Any]:
    """The replace mechanism: read the installed manifest and the shipped
    manifest, compute the diff, and apply it to the project dir (add,
    delete, modify, rename). Writes the new installed manifest. Returns
    the diff report plus the installed paths.

    The hook scripts are written executable. The boot instruction has no
    placeholders and is copied verbatim. Files are only written under the
    project dir; nothing is written outside it."""
    if harness not in ("claude", "codex"):
        raise ValueError(f"no static layout for harness {harness!r} (known: claude, codex)")
    project = Path(project_dir)
    if not project.is_dir():
        raise ValueError(f"project directory {str(project)!r} does not exist")
    mcp_command = mcp_command or app_binary_path()
    shipped = load_shipped_manifest()
    installed = read_installed_manifest(project)
    diff = compute_diff(installed, shipped, harness, project, mcp_command)
    hooks_dir = _hooks_dir(harness, project)
    shipped_by_dest = {
        entry["dest"]: entry for entry in shipped["files"]
        if entry["harness"] in (harness, "both")
    }
    applied: list[str] = []
    for dest in diff["added"] + diff["modified"]:
        entry = shipped_by_dest[dest]
        src = BOOTSTRAP_DIR / entry["src"]
        text = _substitute(_static_text(src), mcp_command, hooks_dir)
        target = project / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        if target.suffix == ".sh":
            target.chmod(0o755)
        applied.append(str(target))
    for old, new in diff["renamed"]:
        entry = shipped_by_dest[new]
        src = BOOTSTRAP_DIR / entry["src"]
        text = _substitute(_static_text(src), mcp_command, hooks_dir)
        target = project / new
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        if target.suffix == ".sh":
            target.chmod(0o755)
        applied.append(str(target))
        (project / old).unlink(missing_ok=True)
    for dest in diff["deleted"]:
        (project / dest).unlink(missing_ok=True)
    # The installed manifest records the new state (the files now in the
    # project, with their installed hashes, and the app version).
    new_files_by_dest: dict[str, dict[str, str]] = {}
    if installed is not None:
        for entry in installed["files"]:
            if entry.get("harness") not in (harness, "both"):
                dest = str(entry.get("dest") or "")
                if dest:
                    new_files_by_dest[dest] = dict(entry)
    for dest, entry in shipped_by_dest.items():
        new_files_by_dest[dest] = _installed_entry(dest, entry["harness"], project)
    new_files = [new_files_by_dest[dest] for dest in sorted(new_files_by_dest)]
    manifest_path = installed_manifest_path(project)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps({"app_version": __version__, "files": new_files}, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    return {**diff, "installed": applied, "manifest": str(manifest_path)}
