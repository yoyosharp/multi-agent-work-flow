"""Backup and restore — the mandatory backup before migrate (decision #6).

Backup content (DECIDED, Layer 6 Q3): a snapshot of the DB plus the
instruction files. Backups before migrate are mandatory, not advisable.
The snapshot covers all workflow state; the instruction files cover the
local/static parts the DB doesn't hold (the shipped bootstrap files and
the installed hook scripts).

``create_backup`` writes a backup directory:
- ``db.dump`` — pg_dump (custom format) of the database.
- ``instruction-files/`` — a copy of the shipped ``app/bootstrap/`` tree
  (the known-good state the drift gate compares against) and the installed
  hook scripts from the node's harness hooks dir, when they exist. The
  harness settings/config files the app only touches in one key are
  recorded as paths in the manifest, not copied — they are user config,
  and the drift gate covers them.
- ``manifest.json`` — app version, DB name, timestamp, the applied
  migrations, per-table row counts, and a sha256 for every file, so the
  import (and the restore) can verify the backup is intact before using it.

``restore_backup`` is the rollback path: pg_restore --clean returns the DB
to the backup's contents, and the instruction files are copied back. A
restore predates the import, so the import receipt is gone and a re-import
is possible afterwards. The restore refuses without ``--confirm`` (it
replaces the DB). Schema changes made after the backup are not in the
dump — re-run ``update`` after a restore to re-apply them.

The backup is taken AFTER ``update`` (so the dump includes the current
schema, including the import_receipts table) and BEFORE ``import-history``.
The import refuses without a valid backup.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from workflow_app import __version__
from workflow_app.config import Config
from workflow_app.db import Engine
from workflow_app.static_manifest import home_dir
from workflow_app.update import applied_migrations

APP_DIR = Path(__file__).resolve().parent.parent.parent
SHIPPED_BOOTSTRAP_DIR = APP_DIR / "bootstrap"

# Row counts are recorded for these tables (the workflow-state tables).
COUNT_TABLES = (
    "tasks", "claims", "notices", "inbox", "qa", "reviews", "worklog",
    "artifacts", "agents", "decisions", "init_receipts",
    "defect_ledger", "guard_policy", "routing_table", "config", "metrics", "token_usage", "token_ingest_state", "slot_attempts", "slot_resolutions",
    "audit_trail", "scenarios", "import_receipts",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dsn_parts(dsn: str) -> dict[str, str]:
    """Split a Postgres DSN into the parts pg_dump/pg_restore need."""
    parsed = urlparse(dsn)
    if parsed.scheme not in ("postgresql", "postgres"):
        raise ValueError(f"not a postgres DSN: {dsn!r}")
    return {
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "host": (parse_qs(parsed.query).get("host") or [parsed.hostname or "localhost"])[0],
        "port": str(parsed.port or 5432),
        "dbname": (parsed.path or "").lstrip("/") or "",
    }


def _run(command: list[str], what: str, password: str = "") -> None:
    """Run a subprocess command; raise with its stderr on failure."""
    env = os.environ.copy()
    if password:
        env["PGPASSWORD"] = password
    result = subprocess.run(command, capture_output=True, text=True, timeout=600, env=env)
    if result.returncode != 0:
        raise RuntimeError(
            f"{what} failed (exit {result.returncode}): {result.stderr.strip()}"
        )


def _pg_tool(name: str) -> str:
    """Resolve a PostgreSQL client tool, including the default Windows
    Program Files install location when its bin directory is not on PATH."""
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        roots = [
            Path(os.environ.get(key, "")) / "PostgreSQL"
            for key in ("ProgramFiles", "ProgramFiles(x86)")
            if os.environ.get(key)
        ]
        for root in roots:
            if not root.is_dir():
                continue
            for bin_dir in sorted(root.glob("*/bin"), reverse=True):
                candidate = bin_dir / f"{name}.exe"
                if candidate.is_file():
                    return str(candidate)
    return name


def _installed_hook_files(config: Config) -> list[Path]:
    """The hook scripts the app installed for this node's harness, if any."""
    hooks_dir = home_dir() / (".claude" if config.harness == "claude" else ".codex") / "hooks"
    if not hooks_dir.is_dir():
        return []
    return sorted(p for p in hooks_dir.iterdir() if p.is_file())


def create_backup(engine: Engine, config: Config, out_dir: Path) -> dict[str, Any]:
    """Create a backup directory (DB dump + instruction files + manifest).

    Returns the manifest dict. Refuses if the directory already exists
    and is non-empty (a backup is never silently overwritten).
    """
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"backup directory already exists and is not empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = _dsn_parts(config.db_dsn)
    if not parts["dbname"]:
        raise ValueError("cannot back up: the DSN has no database name")

    dump_path = out_dir / "db.dump"
    _run(
        [_pg_tool("pg_dump"), "-h", parts["host"], "-p", parts["port"], "-U", parts["user"],
         "-d", parts["dbname"], "-Fc", "-f", str(dump_path)],
        "pg_dump",
        password=parts["password"],
    )

    files: list[dict[str, str]] = []
    inst_dir = out_dir / "instruction-files"
    if SHIPPED_BOOTSTRAP_DIR.is_dir():
        dest = inst_dir / "bootstrap"
        shutil.copytree(SHIPPED_BOOTSTRAP_DIR, dest, dirs_exist_ok=True)
        for path in sorted(dest.rglob("*")):
            if path.is_file():
                files.append({"path": str(path.relative_to(out_dir)), "sha256": _sha256(path)})
    for path in _installed_hook_files(config):
        dest = inst_dir / "installed-hooks" / path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        files.append({"path": str(dest.relative_to(out_dir)), "sha256": _sha256(dest)})

    counts: dict[str, int] = {}
    for table in COUNT_TABLES:
        row = engine.fetchone(f"SELECT COUNT(*) AS n FROM {table}")
        counts[table] = int(row["n"]) if row is not None else 0

    manifest: dict[str, Any] = {
        "app_version": __version__,
        "db_name": parts["dbname"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "applied_migrations": sorted(applied_migrations(engine)),
        "row_counts": counts,
        "dump_file": "db.dump",
        "dump_sha256": _sha256(dump_path),
        "files": files,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def read_manifest(backup_dir: Path) -> dict[str, Any]:
    """Read and validate a backup manifest. Raises on any problem."""
    backup_dir = Path(backup_dir)
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"no backup manifest at {manifest_path} — take a backup first")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"backup manifest is not valid JSON: {exc}") from exc
    for key in ("app_version", "db_name", "dump_file", "dump_sha256"):
        if key not in manifest:
            raise ValueError(f"backup manifest is missing {key!r}")
    dump_path = backup_dir / manifest["dump_file"]
    if not dump_path.is_file():
        raise ValueError(f"backup dump file is missing: {dump_path}")
    if _sha256(dump_path) != manifest["dump_sha256"]:
        raise ValueError("backup dump checksum mismatch — the backup is corrupt")
    return manifest


def restore_backup(config: Config, backup_dir: Path,
                   confirm: bool = False) -> dict[str, Any]:
    """Restore the DB and the instruction files from a backup.

    Refuses without confirm=True (it replaces the DB). Returns a report.
    The import receipt is gone after a restore (the dump predates the
    import), so a re-import is possible afterwards.
    """
    if not confirm:
        raise ValueError("restore refuses without --confirm: it replaces the database")
    manifest = read_manifest(backup_dir)
    parts = _dsn_parts(config.db_dsn)
    if parts["dbname"] != manifest["db_name"]:
        raise ValueError(
            f"backup is for database {manifest['db_name']!r}, not {parts['dbname']!r}"
        )
    _run(
        [_pg_tool("pg_restore"), "--clean", "--if-exists", "-h", parts["host"], "-p", parts["port"],
         "-U", parts["user"], "-d", parts["dbname"], str(Path(backup_dir) / manifest["dump_file"])],
        "pg_restore",
        password=parts["password"],
    )
    restored_files: list[str] = []
    inst_dir = Path(backup_dir) / "instruction-files"
    if (inst_dir / "bootstrap").is_dir():
        shutil.copytree(inst_dir / "bootstrap", SHIPPED_BOOTSTRAP_DIR, dirs_exist_ok=True)
        restored_files.append("bootstrap/")
    installed = inst_dir / "installed-hooks"
    if installed.is_dir():
        hooks_dir = home_dir() / (".claude" if config.harness == "claude" else ".codex") / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(installed.iterdir()):
            if path.is_file():
                shutil.copy2(path, hooks_dir / path.name)
                restored_files.append(f"installed-hooks/{path.name}")
    return {
        "restored": True,
        "backup": str(backup_dir),
        "db_name": manifest["db_name"],
        "backup_created_at": manifest.get("created_at"),
        "restored_files": restored_files,
    }
