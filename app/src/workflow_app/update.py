"""Versioned, explicit, reversible schema migrations.

Design (§5.6): schema migrations are versioned, explicit, reversible. Each
migration is a pair ``NNNN_name.up.sql`` / ``NNNN_name.down.sql`` under the
migrations directory, applied in order. Applied migrations are recorded in the
``schema_migrations`` table (one row per migration, with its checksum, so a
changed file is detected instead of silently re-applied).

The runner is deliberately small: it reads SQL files, runs each ``up`` file in
one transaction, records it. Rollback runs the ``down`` file in one transaction
and removes the record. Nothing here is a design decision — it is the mechanism
the design's migration story needs.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from workflow_app.db import Engine, now_epoch, suppress_audit, use_actor

MIGRATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    migration varchar PRIMARY KEY,
    checksum varchar NOT NULL,
    applied_at bigint
)
"""


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def list_migrations(migrations_dir: Path) -> list[tuple[str, Path, Path]]:
    """Return [(name, up_path, down_path)] sorted by migration name."""
    ups = sorted(migrations_dir.glob("*.up.sql"))
    out: list[tuple[str, Path, Path]] = []
    for up in ups:
        name = up.name[: -len(".up.sql")]
        down = migrations_dir / f"{name}.down.sql"
        if not down.is_file():
            raise FileNotFoundError(f"migration {name} has no down file: {down}")
        out.append((name, up, down))
    return out


def ensure_migrations_table(engine: Engine) -> None:
    engine.execute(MIGRATIONS_TABLE_SQL)


def applied_migrations(engine: Engine) -> dict[str, str]:
    """Return {migration name: checksum} for applied migrations."""
    ensure_migrations_table(engine)
    rows = engine.fetchall("SELECT migration, checksum FROM schema_migrations")
    return {row["migration"]: row["checksum"] for row in rows}


def pending_migrations(engine: Engine, migrations_dir: Path) -> list[tuple[str, Path, Path]]:
    applied = applied_migrations(engine)
    pending: list[tuple[str, Path, Path]] = []
    for name, up, down in list_migrations(migrations_dir):
        if name in applied:
            # A changed file is an error, not a silent re-apply.
            if applied[name] != _checksum(up.read_text(encoding="utf-8")):
                raise ValueError(f"migration {name} changed after it was applied")
            continue
        pending.append((name, up, down))
    return pending


def apply_migrations(engine: Engine, migrations_dir: Path) -> list[str]:
    """Apply all pending migrations in order. Returns the names applied."""
    use_actor("system")
    applied: list[str] = []
    for name, up, _down in pending_migrations(engine, migrations_dir):
        sql = up.read_text(encoding="utf-8")
        with engine.transaction(), suppress_audit():
            engine.execute(sql)
            engine.execute(
                "INSERT INTO schema_migrations (migration, checksum, applied_at) VALUES (%s, %s, %s)",
                (name, _checksum(sql), now_epoch()),
            )
        applied.append(name)
    return applied


def rollback_migration(engine: Engine, migrations_dir: Path, name: str) -> None:
    """Roll back one applied migration (its down file, one transaction)."""
    applied = applied_migrations(engine)
    if name not in applied:
        raise ValueError(f"migration {name} is not applied")
    down = migrations_dir / f"{name}.down.sql"
    if not down.is_file():
        raise FileNotFoundError(f"migration {name} has no down file: {down}")
    use_actor("system")
    sql = down.read_text(encoding="utf-8")
    with engine.transaction(), suppress_audit():
        engine.execute(sql)
        engine.execute("DELETE FROM schema_migrations WHERE migration = %s", (name,))
