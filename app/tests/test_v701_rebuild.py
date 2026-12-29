"""v7.0.1 rebuild tests: the static manifest, `init`, the new `migrate`,
and the `update` rename. The init/migrate tests run against a scratch
database (``workflow_rebuild_test``), never the live dev DB and never the
live .history/ — the migrate import reads only the real fixture in
``tests/fixtures/history-real/``.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pytest

from workflow_app.backup import create_backup
from workflow_app.config import Config, load_config
from workflow_app.db import connect
from workflow_app.selftest import create_scratch_db, drop_scratch_db, ensure_template_db
from workflow_app.update import apply_migrations
from workflow_app.seeds import apply_seeds

APP_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = APP_DIR / "migrations"
SEEDS_DIR = APP_DIR / "seeds"
REAL_FIXTURE_DIR = APP_DIR / "tests" / "fixtures" / "history-real"
SCRATCH_DB = "workflow_rebuild_test"
from workflow_app import __version__ as APP_VERSION  # manifest must match package


def _scratch_dsn() -> str:
    # _replace_db preserves a socket DSN's ?host=<dir> query — a plain
    # rsplit("/") would eat the socket path and point at a dead socket.
    from workflow_app.selftest import _replace_db

    return _replace_db(load_config().db_dsn, SCRATCH_DB)


def _create_scratch_db() -> None:
    """A fresh scratch DB, created as the DSN user (no privilege
    escalation — see workflow_app.selftest.create_scratch_db)."""
    create_scratch_db(load_config().db_dsn, SCRATCH_DB)


def _drop_scratch_db() -> None:
    drop_scratch_db(load_config().db_dsn, SCRATCH_DB)


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="no local Postgres")


def _setup_scratch() -> tuple[object, Config]:
    """A fresh scratch DB with the schema (including 0010) and the seeds."""
    create_scratch_db(load_config().db_dsn, SCRATCH_DB,
                      template=ensure_template_db(load_config().db_dsn, APP_DIR))
    config = Config(db_dsn=_scratch_dsn())
    engine = connect(config.db_dsn)
    return engine, config


@pytest.fixture()
def scratch(tmp_path, monkeypatch):
    engine, config = _setup_scratch()
    monkeypatch.setenv("WORKFLOW_DB_DSN", _scratch_dsn())
    monkeypatch.setenv("WORKFLOW_RUN_DIR", str(tmp_path / "run"))
    try:
        yield engine, config, tmp_path
    finally:
        engine.close()
        _drop_scratch_db()


TEST_NODE_ID = "test-v701-node"


def _register_node(engine, tmp_path: Path, node_id: str = TEST_NODE_ID) -> None:
    """Simulate install having run on this node: the node_id file in the
    run dir plus the nodes row it records."""
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "node_id").write_text(node_id + "\n", encoding="utf-8")
    engine.execute(
        "INSERT INTO nodes (node_id) VALUES (%s) ON CONFLICT (node_id) DO NOTHING",
        (node_id,),
    )


def _insert_project(engine, project_id: str, repo: str, harness: str,
                    version: str | None) -> None:
    """A project row plus its per-node location row (item 1 schema)."""
    engine.execute(
        "INSERT INTO projects (project_id, name, workflow_version) VALUES (%s, %s, %s)",
        (project_id, project_id, version),
    )
    engine.execute(
        """INSERT INTO project_locations (project_id, node_id, repo, harness)
           VALUES (%s, %s, %s, %s)""",
        (project_id, TEST_NODE_ID, repo, harness),
    )


def _project(engine, project_id: str) -> dict | None:
    return engine.fetchone(
        """SELECT p.project_id, p.name, l.repo, l.harness, p.workflow_version
           FROM projects p LEFT JOIN project_locations l
             ON l.project_id = p.project_id AND l.node_id = %s
           WHERE p.project_id = %s""",
        (TEST_NODE_ID, project_id),
    )


# --- the static manifest -------------------------------------------------


def test_shipped_manifest_lists_files_with_sha256() -> None:
    """The shipped manifest lists the current version's static files with
    a sha256 that matches the shipped file's content."""
    from workflow_app.static_manifest import (
        BOOTSTRAP_DIR,
        build_shipped_manifest,
        load_shipped_manifest,
    )

    manifest = build_shipped_manifest()
    assert manifest["app_version"] == APP_VERSION
    assert len(manifest["files"]) == 17  # reviewer command/skill removed
    assert not any("reviewer" in f["dest"] for f in manifest["files"])
    for entry in manifest["files"]:
        assert entry["sha256"]
        assert (BOOTSTRAP_DIR / entry["src"]).is_file()
        assert entry["dest"].endswith((".md", ".sh", ".ps1"))
    # The generated file on disk matches what the builder produces.
    assert load_shipped_manifest() == manifest


def test_compute_diff_add_modify_delete_rename(tmp_path: Path) -> None:
    """The diff distinguishes added / deleted / modified / renamed /
    unchanged files. Built from a real installed manifest (the installed
    hashes are of the substituted files), then perturbed."""
    from workflow_app.static_manifest import (
        apply_static_files,
        build_shipped_manifest,
        compute_diff,
        read_installed_manifest,
    )

    project = tmp_path / "project"
    project.mkdir()
    apply_static_files(str(project), "claude")
    installed = read_installed_manifest(project)
    assert installed is not None
    shipped = build_shipped_manifest()
    by_dest = {f["dest"]: dict(f) for f in installed["files"]}
    # Modified: the wake-gate drifted on disk (its content no longer
    # matches the shipped file). The recorded hash is irrelevant — the
    # diff reads the actual file.
    wake = project / ".claude" / "hooks" / "wake-gate.sh"
    wake.write_text(wake.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    # Stale: a file the shipped manifest no longer lists (recorded in the
    # installed manifest and still on disk).
    stale = project / ".claude" / "hooks" / "old-hook.sh"
    stale.write_text("# stale\n", encoding="utf-8")
    by_dest[".claude/hooks/old-hook.sh"] = {
        "src": "hooks/old-hook.sh", "dest": ".claude/hooks/old-hook.sh",
        "harness": "claude", "sha256": "1" * 64,
    }
    # Renamed: the domain-guard at its old path (same installed hash),
    # both in the record and on disk.
    guard = by_dest.pop(".claude/hooks/domain-guard.sh")
    by_dest[".claude/hooks/old-guard.sh"] = {
        **guard, "dest": ".claude/hooks/old-guard.sh",
    }
    (project / ".claude" / "hooks" / "domain-guard.sh").rename(
        project / ".claude" / "hooks" / "old-guard.sh"
    )
    # Added: the boot instruction is missing from the installed manifest.
    del by_dest[".workflow/boot-instruction.md"]
    installed = {"app_version": installed["app_version"], "files": list(by_dest.values())}
    diff = compute_diff(installed, shipped, "claude", project)
    assert ".claude/hooks/wake-gate.sh" in diff["modified"]
    assert ".claude/hooks/old-hook.sh" in diff["deleted"]
    assert ".workflow/boot-instruction.md" in diff["added"]
    assert [".claude/hooks/old-guard.sh", ".claude/hooks/domain-guard.sh"] in diff["renamed"]
    # The codex hook is not in the claude diff at all (harness-filtered).
    assert ".codex/hooks/domain-guard.sh" not in diff["added"]


def test_apply_static_files_and_installed_manifest(tmp_path: Path) -> None:
    """Applying the manifest writes the files, makes the hooks executable,
    and records the installed manifest in the project dir."""
    from workflow_app.static_manifest import (
        apply_static_files,
        read_installed_manifest,
    )

    project = tmp_path / "project"
    project.mkdir()
    report = apply_static_files(str(project), "claude")
    assert report["added"]
    assert (project / ".claude" / "hooks" / "domain-guard.sh").is_file()
    assert (project / ".claude" / "hooks" / "wake-gate.sh").is_file()
    assert (project / ".workflow" / "boot-instruction.md").is_file()
    assert os.access(project / ".claude" / "hooks" / "domain-guard.sh", os.X_OK)
    installed = read_installed_manifest(project)
    assert installed["app_version"] == APP_VERSION
    # The installed manifest records the claude files only (harness-filtered).
    assert {f["dest"] for f in installed["files"]} == {
        ".claude/hooks/domain-guard.sh",
        ".claude/hooks/wake-gate.sh",
        ".claude/hooks/domain-guard.ps1",
        ".claude/hooks/wake-gate.ps1",
        ".workflow/boot-instruction.md",
        ".claude/commands/control-plane.md",
        ".claude/commands/worker.md",
        ".claude/commands/grill.md",
        ".claude/commands/helper.md",
        ".claude/commands/shutdown.md",
    }
    # Applying again is a no-op: everything is ok.
    report = apply_static_files(str(project), "claude")
    assert not report["added"] and not report["modified"] and not report["deleted"]
    assert len(report["ok"]) == 10
    # A drifted file is restored, and a stale file (recorded in the
    # installed manifest and still on disk) is removed. A stray file on
    # disk that the manifest never recorded is NOT removed — the app
    # never deletes files it did not install.
    victim = project / ".claude" / "hooks" / "domain-guard.sh"
    victim.write_text(victim.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    stale = project / ".claude" / "hooks" / "old-hook.sh"
    stale.write_text("# stale\n", encoding="utf-8")
    stray = project / ".claude" / "hooks" / "my-hook.sh"
    stray.write_text("# mine\n", encoding="utf-8")
    manifest_path = project / ".workflow" / "static-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"].append({
        "src": "hooks/old-hook.sh", "dest": ".claude/hooks/old-hook.sh",
        "harness": "claude", "sha256": "1" * 64,
    })
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    report = apply_static_files(str(project), "claude")
    assert ".claude/hooks/domain-guard.sh" in report["modified"]
    assert ".claude/hooks/old-hook.sh" in report["deleted"]
    assert not stale.exists()
    assert stray.exists()  # never installed by the app — left alone
    assert "# drift" not in victim.read_text(encoding="utf-8")


# --- init ----------------------------------------------------------------


@requires_db
def test_init_registers_fresh_project(scratch, tmp_path: Path, capsys) -> None:
    """init creates the project row, seeds its config from the global
    defaults, serves the static resources, and confirms. A fresh project
    (no .history/) is post-v7 from birth."""
    from workflow_app.bootstrap import drift_check
    from workflow_app.cli import cmd_init

    engine, _config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "fresh-project"
    project_dir.mkdir()
    rc = cmd_init(argparse.Namespace(
        name="fresh-proj", location=str(project_dir), harness="claude",
    ))
    assert rc == 0
    row = _project(engine, "fresh-proj")
    assert row is not None
    assert row["harness"] == "claude"
    assert row["workflow_version"] == APP_VERSION
    assert row["repo"] == str(project_dir)
    # The config is seeded from the global defaults.
    config_rows = engine.fetchall(
        "SELECT config_key FROM config WHERE scope = 'project' AND project_id = %s",
        ("fresh-proj",),
    )
    global_rows = engine.fetchall("SELECT config_key FROM config WHERE scope = 'global'")
    assert {r["config_key"] for r in config_rows} == {r["config_key"] for r in global_rows}
    # The static resources are served, and drift-check is clean.
    assert (project_dir / ".claude" / "hooks" / "domain-guard.sh").is_file()
    result = drift_check("claude", str(project_dir))
    assert not result["drifted"] and not result["missing"], result
    # Registration git-ignores .workflow/ from the inside (v7.0.2) and reports it.
    assert (project_dir / ".workflow" / ".gitignore").read_text(encoding="utf-8") == "*\n!.gitignore\n"
    assert ".workflow/.gitignore" in capsys.readouterr().out


@requires_db
def test_init_pre_v7_project_has_null_version(scratch, tmp_path: Path) -> None:
    """init on a repo with .history/ records the project as pre-v7
    (workflow_version NULL) — the history is imported by migrate."""
    from workflow_app.cli import cmd_init

    engine, _config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "old-project"
    (project_dir / ".history").mkdir(parents=True)
    rc = cmd_init(argparse.Namespace(
        name="old-proj", location=str(project_dir), harness="codex",
    ))
    assert rc == 0
    row = _project(engine, "old-proj")
    assert row is not None
    assert row["harness"] == "codex"
    assert row["workflow_version"] is None


@requires_db
def test_init_refuses_duplicate_and_missing_dir(scratch, tmp_path: Path, capsys) -> None:
    """init fails fast on an existing project id and on a missing repo
    dir (fail closed)."""
    from workflow_app.cli import cmd_init

    engine, _config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    assert cmd_init(argparse.Namespace(
        name="dup-proj", location=str(project_dir), harness="claude",
    )) == 0
    assert cmd_init(argparse.Namespace(
        name="dup-proj", location=str(project_dir), harness="claude",
    )) == 1
    assert "already registered on this node" in capsys.readouterr().err
    assert cmd_init(argparse.Namespace(
        name="other-proj", location=str(tmp_path / "no-such-dir"), harness="claude",
    )) == 1
    assert "does not exist" in capsys.readouterr().err
    assert cmd_init(argparse.Namespace(
        name="other-proj", location=str(project_dir), harness="gemini",
    )) == 1
    assert "unknown harness" in capsys.readouterr().err
    # The duplicate was not overwritten, and the refused ones were not created.
    assert _project(engine, "dup-proj") is not None
    assert _project(engine, "other-proj") is None


# --- migrate -------------------------------------------------------------


@requires_db
def test_migrate_post_v7_replaces_static_files(scratch, tmp_path: Path, capsys) -> None:
    """A post-v7 project migrates by replacing the static files via the
    manifest: a drifted file is restored."""
    from workflow_app.bootstrap import install_static_resources
    from workflow_app.cli import cmd_migrate

    engine, _config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "post-v7"
    project_dir.mkdir()
    install_static_resources("claude", str(project_dir))
    _insert_project(engine, "post-v7", str(project_dir), "claude", APP_VERSION)
    victim = project_dir / ".claude" / "hooks" / "domain-guard.sh"
    victim.write_text(victim.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    rc = cmd_migrate(argparse.Namespace(name="post-v7", backup=None, normalized=None))
    assert rc == 0
    assert "post-v7" in capsys.readouterr().out
    assert "# drift" not in victim.read_text(encoding="utf-8")


@requires_db
def test_migrate_fail_fast_no_backup(scratch, tmp_path: Path, capsys) -> None:
    """Pre-v7, no valid backup: migrate refuses and tells the user to run
    `backup` first."""
    from workflow_app.cli import cmd_migrate

    engine, _config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "pre-v7"
    (project_dir / ".history").mkdir(parents=True)
    _insert_project(engine, "pre-v7", str(project_dir), "claude", None)
    rc = cmd_migrate(argparse.Namespace(name="pre-v7", backup=None, normalized=None))
    assert rc == 1
    assert "run `backup` first" in capsys.readouterr().err


@requires_db
def test_migrate_fail_fast_not_normalized_serves_instruction(scratch, tmp_path: Path, capsys) -> None:
    """Pre-v7, backup exists but the data is not normalized: migrate
    refuses, serves the normalization instruction into the project dir,
    and tells the user to stop the app and normalize first."""
    from workflow_app.cli import cmd_migrate

    engine, config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "pre-v7"
    (project_dir / ".history").mkdir(parents=True)
    _insert_project(engine, "pre-v7", str(project_dir), "claude", None)
    backup_dir = tmp_path / "backup"
    create_backup(engine, config, backup_dir)
    rc = cmd_migrate(argparse.Namespace(
        name="pre-v7", backup=str(backup_dir), normalized=None,
    ))
    assert rc == 1
    err = capsys.readouterr().err
    assert "not normalized" in err
    assert "stop the app" in err
    instruction = project_dir / ".workflow" / "normalization-instruction.md"
    assert instruction.is_file()
    text = instruction.read_text(encoding="utf-8")
    assert APP_VERSION in text
    assert str(project_dir / ".history") in text


@requires_db
def test_migrate_fail_fast_app_running(scratch, tmp_path: Path, monkeypatch, capsys) -> None:
    """Pre-v7, backup exists and the data is normalized but the app is
    running: migrate refuses and tells the user to stop the app first."""
    import workflow_app.daemon as daemon_module
    from workflow_app.cli import cmd_migrate

    engine, config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "pre-v7"
    (project_dir / ".history").mkdir(parents=True)
    _insert_project(engine, "pre-v7", str(project_dir), "claude", None)
    backup_dir = tmp_path / "backup"
    create_backup(engine, config, backup_dir)
    monkeypatch.setattr(daemon_module, "is_daemon_running", lambda cfg=None: True)
    rc = cmd_migrate(argparse.Namespace(
        name="pre-v7", backup=str(backup_dir), normalized=str(REAL_FIXTURE_DIR),
    ))
    assert rc == 1
    assert "stop the app first" in capsys.readouterr().err


@requires_db
def test_migrate_pre_v7_imports_normalized_data(scratch, tmp_path: Path, monkeypatch) -> None:
    """Pre-v7, all preconditions pass: migrate runs the import on the
    normalized data and marks the project post-v7 (current version)."""
    import workflow_app.daemon as daemon_module
    from workflow_app.cli import cmd_migrate

    engine, config, _tmp = scratch
    _register_node(engine, tmp_path)
    project_dir = tmp_path / "pre-v7"
    (project_dir / ".history").mkdir(parents=True)
    _insert_project(engine, "pre-v7", str(project_dir), "claude", None)
    backup_dir = tmp_path / "backup"
    create_backup(engine, config, backup_dir)
    monkeypatch.setattr(daemon_module, "is_daemon_running", lambda cfg=None: False)
    rc = cmd_migrate(argparse.Namespace(
        name="pre-v7", backup=str(backup_dir), normalized=str(REAL_FIXTURE_DIR),
    ))
    assert rc == 0
    row = _project(engine, "pre-v7")
    assert row["workflow_version"] == APP_VERSION
    tasks = engine.fetchone("SELECT COUNT(*) AS n FROM tasks")["n"]
    assert tasks == 3
    receipt = engine.fetchone(
        "SELECT receipt_id FROM import_receipts WHERE project_id = %s", ("pre-v7",)
    )
    assert receipt is not None


@requires_db
def test_migrate_refuses_unknown_project(scratch, capsys) -> None:
    """migrate on a project id that was never registered refuses and
    points at init."""
    from workflow_app.cli import cmd_migrate

    engine, _config, tmp_path = scratch
    _register_node(engine, tmp_path)
    rc = cmd_migrate(argparse.Namespace(name="no-such-proj", backup=None, normalized=None))
    assert rc == 1
    assert "run init first" in capsys.readouterr().err


# --- update (the renamed app-level command) ------------------------------


def test_parser_has_update_and_project_migrate() -> None:
    """The CLI now has `update` (the app-level command, renamed from
    `migrate`) and `migrate` (project-migration, requiring --name)."""
    from workflow_app.cli import build_parser

    parser = build_parser()
    args = parser.parse_args(["update"])
    assert args.command == "update"
    args = parser.parse_args(["migrate", "--name", "proj"])
    assert args.command == "migrate"
    assert args.name == "proj"
    args = parser.parse_args(["init", "--name", "p", "--location", "/x", "--harness", "claude"])
    assert args.command == "init"
    assert args.name == "p" and args.location == "/x" and args.harness == "claude"
    # The old app-level `migrate` (no --name) is gone.
    with pytest.raises(SystemExit):
        parser.parse_args(["migrate"])


@requires_db
def test_update_cli_applies_0010(scratch) -> None:
    """`update` applies the pending migrations — including 0010, which
    adds the harness and workflow_version columns to projects."""
    from workflow_app.cli import cmd_update

    engine, _config, _tmp = scratch
    assert cmd_update(argparse.Namespace()) == 0
    cols = engine.fetchall(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'projects' AND column_name = 'workflow_version'"
    )
    assert {r["column_name"] for r in cols} == {"workflow_version"}
    tables = engine.fetchall(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_name IN ('nodes', 'project_locations')"
    )
    assert {r["table_name"] for r in tables} == {"nodes", "project_locations"}
