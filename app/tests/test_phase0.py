"""Phase 0 tests: config, the engine port, the migration runner, the CLI.

These tests need a live Postgres (the local dev cluster, database `workflow`).
They are skipped when the DB is unreachable, so the suite stays green on a
machine without Postgres — but Phase 0 is only verified when they actually run.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from workflow_app import __version__
from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.update import (
    applied_migrations,
    apply_migrations,
    pending_migrations,
    rollback_migration,
)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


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


def test_version_and_config() -> None:
    assert __version__.startswith("7.")
    config = load_config()
    assert config.db_dsn
    assert config.board_host == "127.0.0.1"  # the board serves localhost only
    assert config.lock_stale_seconds == 3600


@requires_db
def test_engine_health_and_crud() -> None:
    engine = connect(load_config().db_dsn)
    try:
        assert engine.health()["ok"] is True
        engine.execute("CREATE TEMP TABLE phase0_probe (n int)")
        assert engine.execute("INSERT INTO phase0_probe (n) VALUES (1)") == 1
        assert engine.fetchone("SELECT n FROM phase0_probe") == {"n": 1}
        assert engine.fetchall("SELECT n FROM phase0_probe") == [{"n": 1}]
    finally:
        engine.close()


@requires_db
def test_migrations_apply_and_roll_back() -> None:
    engine = connect(load_config().db_dsn)
    try:
        applied = apply_migrations(engine, MIGRATIONS_DIR)
        assert "0001_init" in applied_migrations(engine)
        assert engine.fetchone("SELECT meta_value FROM app_meta WHERE meta_key = 'app_version'") == {
            "meta_value": __version__
        }
        # Idempotent: a second apply changes nothing.
        assert apply_migrations(engine, MIGRATIONS_DIR) == []
        # Rollback removes the migration and the table; re-apply restores it.
        # 0014/0015 also touch app_meta, so they roll back with 0001 and
        # re-apply after it (0015 restores the current app_version).
        rollback_migration(engine, MIGRATIONS_DIR, "0015_app_version")
        rollback_migration(engine, MIGRATIONS_DIR, "0014_audit_columns")
        rollback_migration(engine, MIGRATIONS_DIR, "0001_init")
        assert "0001_init" not in applied_migrations(engine)
        assert apply_migrations(engine, MIGRATIONS_DIR) == [
            "0001_init", "0014_audit_columns", "0015_app_version",
        ]
        # Restore the version explicitly so the shared dev DB is left at
        # the current version for the next run.
        engine.execute(
            "UPDATE app_meta SET meta_value = %s WHERE meta_key = 'app_version'",
            (__version__,),
        )
    finally:
        engine.close()


@requires_db
def test_pending_is_empty_after_apply() -> None:
    engine = connect(load_config().db_dsn)
    try:
        apply_migrations(engine, MIGRATIONS_DIR)
        assert pending_migrations(engine, MIGRATIONS_DIR) == []
    finally:
        engine.close()
