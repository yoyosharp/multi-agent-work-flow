"""v7.0.2 tests: the selftest scratch DB is created as the DSN user (no
privilege escalation), and migration 0011 records the app version.

The scratch-DB helpers (``create_scratch_db`` / ``drop_scratch_db`` in
``workflow_app.selftest``) connect to the DSN's own database with
autocommit and run DROP/CREATE DATABASE as SQL — CREATE DATABASE cannot
run inside a transaction block. The DSN user needs CREATEDB (one-time,
as the postgres superuser: ALTER USER workflow CREATEDB;). This replaced
the old ``sudo -n -u postgres dropdb/createdb`` calls, which failed on
machines without passwordless sudo to the postgres superuser (the
work-PC failure that prompted v7.0.2).

The DB tests below run against a scratch database
(``workflow_v702_test``), never the live dev DB.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from workflow_app import __version__
from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.selftest import create_scratch_db, drop_scratch_db
from workflow_app.update import applied_migrations, apply_migrations

APP_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = APP_DIR / "migrations"
SCRATCH_DB = "workflow_v702_test"


def _scratch_dsn() -> str:
    # _replace_db preserves a socket DSN's ?host=<dir> query — a plain
    # rsplit("/") would eat the socket path and point at a dead socket.
    from workflow_app.selftest import _replace_db

    return _replace_db(load_config().db_dsn, SCRATCH_DB)


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


def _has_createdb() -> bool:
    """The DSN user can create databases (the one-time CREATEDB grant)."""
    try:
        engine = connect(load_config().db_dsn)
        try:
            row = engine.fetchone(
                "SELECT rolcreatedb FROM pg_roles WHERE rolname = current_user"
            )
            return bool(row and row["rolcreatedb"])
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="no local Postgres")
requires_createdb = pytest.mark.skipif(
    not _has_createdb(),
    reason="DSN user has no CREATEDB (one-time, as the postgres superuser: "
    "ALTER USER workflow CREATEDB;)",
)


def test_scratch_db_helpers_use_no_sudo() -> None:
    """The scratch-DB helpers never shell out to sudo (or anything else)
    — they are pure SQL over the DSN connection."""
    for helper in (create_scratch_db, drop_scratch_db):
        source = inspect.getsource(helper)
        assert "sudo" not in source
        assert "subprocess" not in source


@requires_db
@requires_createdb
def test_create_drop_scratch_db_roundtrip() -> None:
    """Create/drop is idempotent and the created DB is owned by the DSN
    user (the old createdb -O workflow behaviour, without sudo)."""
    admin_dsn = load_config().db_dsn
    try:
        create_scratch_db(admin_dsn, SCRATCH_DB)
        engine = connect(admin_dsn)
        try:
            owner = engine.fetchone(
                "SELECT pg_get_userbyid(datdba) AS owner, current_user AS me "
                "FROM pg_database WHERE datname = %s",
                (SCRATCH_DB,),
            )
            assert owner is not None
            assert owner["owner"] == owner["me"]
        finally:
            engine.close()
        # Creating again is a no-op (DROP IF EXISTS first).
        create_scratch_db(admin_dsn, SCRATCH_DB)
        drop_scratch_db(admin_dsn, SCRATCH_DB)
        engine = connect(admin_dsn)
        try:
            assert engine.fetchone(
                "SELECT 1 AS n FROM pg_database WHERE datname = %s", (SCRATCH_DB,)
            ) is None
        finally:
            engine.close()
        # Dropping again is a no-op too.
        drop_scratch_db(admin_dsn, SCRATCH_DB)
    finally:
        try:
            drop_scratch_db(admin_dsn, SCRATCH_DB)
        except Exception:
            pass


@requires_db
@requires_createdb
def test_migration_0011_records_app_version() -> None:
    """Applying the migrations to a fresh scratch DB records the current
    app version (migration 0011 sets app_meta.app_version)."""
    admin_dsn = load_config().db_dsn
    create_scratch_db(admin_dsn, SCRATCH_DB)
    try:
        engine = connect(_scratch_dsn())
        try:
            apply_migrations(engine, MIGRATIONS_DIR)
            assert "0011_app_version" in applied_migrations(engine)
            assert engine.fetchone(
                "SELECT meta_value FROM app_meta WHERE meta_key = 'app_version'"
            ) == {"meta_value": __version__}
        finally:
            engine.close()
    finally:
        drop_scratch_db(admin_dsn, SCRATCH_DB)
