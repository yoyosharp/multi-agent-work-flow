"""v7.0.6 fix11: template sync repair (2027-01-02 defect).

Live DB agent_roles plane/worker templates stayed stale after 0058:
its replace() chain silently no-matched diverged DB text,
seed_agent_roles ON CONFLICT DO NOTHING could not repair, and
selftest measured the seed file, not the DB template agents boot
with. Fix: migration 0059 unconditional full-template sync,
seed_agent_roles authoritative upsert, DB-vs-seed hash drift check
wired into selftest and update/seed.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.seeds import (
    agent_role_template_drift, apply_seeds, seed_agent_roles,
    template_sha256, verify_agent_role_templates,
)
from workflow_app.update import apply_migrations, rollback_migration

APP_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = APP_DIR / "migrations"
SEEDS_DIR = APP_DIR / "seeds"
STALE = "STALE DIVERGED TEMPLATE — pre-0058 paragraph that never matched."


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(),
                                 reason="no local Postgres")


def _seed_templates() -> dict[str, str]:
    data = json.loads((SEEDS_DIR / "agent_roles.json").read_text())
    return {r["name"]: r["template"] for r in data["agent_roles"]}


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    apply_migrations(eng, MIGRATIONS_DIR)
    apply_seeds(eng, SEEDS_DIR)
    yield eng
    # Leave the scratch DB in sync for later tests.
    apply_seeds(eng, SEEDS_DIR)
    eng.close()


@requires_db
def test_drift_check_detects_stale_template(engine):
    engine.execute(
        "UPDATE agent_roles SET template = %s WHERE name = 'plane'",
        (STALE,))
    drift = agent_role_template_drift(engine, SEEDS_DIR)
    assert [d["name"] for d in drift] == ["plane"]
    assert drift[0]["db_sha256"] == template_sha256(STALE)
    assert drift[0]["seed_sha256"] == template_sha256(
        _seed_templates()["plane"])
    with pytest.raises(ValueError, match="template drift"):
        verify_agent_role_templates(engine, SEEDS_DIR)


@requires_db
def test_seed_upsert_repairs_diverged_template(engine):
    before = engine.fetchone(
        "SELECT created_at FROM agent_roles WHERE name = 'worker'")
    engine.execute(
        "UPDATE agent_roles SET template = %s, workflow_version = '0.0.0' "
        "WHERE name = 'worker'", (STALE,))
    seed_agent_roles(engine, SEEDS_DIR)
    row = engine.fetchone(
        "SELECT template, workflow_version, created_at, updated_by "
        "FROM agent_roles WHERE name = 'worker'")
    assert row["template"] == _seed_templates()["worker"]
    assert row["workflow_version"] == "7.0.6"
    assert row["created_at"] == before["created_at"]  # preserved
    assert row["updated_by"] == "system"
    assert agent_role_template_drift(engine, SEEDS_DIR) == []


@requires_db
def test_migration_0059_syncs_diverged_row(engine):
    engine.execute(
        "UPDATE agent_roles SET template = %s WHERE name IN "
        "('plane', 'worker')", (STALE,))
    # Re-run 0059 against the diverged rows (rollback first so the
    # migration is pending again; down restores pre-0058 text).
    rollback_migration(engine, MIGRATIONS_DIR, "0059_template_sync_repair")
    assert agent_role_template_drift(engine, SEEDS_DIR)  # pre-0058 text
    applied = apply_migrations(engine, MIGRATIONS_DIR)
    assert applied == ["0059_template_sync_repair"]
    rows = engine.fetchall(
        "SELECT name, template FROM agent_roles ORDER BY name")
    assert {r["name"]: r["template"] for r in rows} == _seed_templates()
    assert agent_role_template_drift(engine, SEEDS_DIR) == []
    verify_agent_role_templates(engine, SEEDS_DIR)  # no raise
