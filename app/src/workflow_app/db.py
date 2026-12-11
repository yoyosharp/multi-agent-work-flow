"""DB connection adapter — the port between the app and the engine.

Design (§2.1): the app never talks to an engine directly; the engine is
swappable behind this port. Application code uses only the ``Engine`` protocol
below. The Postgres implementation is ``PostgresEngine`` (psycopg v3).

The engine is sync-first, central Postgres, hosted locally first (decision #2).
A future engine (e.g. a hosted Postgres elsewhere) is a new implementation of
this same port — no application code changes.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Protocol, Sequence

import psycopg
from psycopg.rows import dict_row


# ---------------------------------------------------------------------------
# JSON-as-TEXT and datetime-as-epoch helpers (v7.0.3, design §3.1)
#
# Structured values are stored as TEXT (a JSON string) and timestamps as
# BIGINT epoch seconds (UTC). These helpers are the one place that knows
# the conversion, so no module hand-rolls it and no Postgres-specific
# JSON/time SQL remains in the app code.
# ---------------------------------------------------------------------------

# Columns that hold epoch seconds (UTC), not datetimes.
EPOCH_FIELDS = frozenset(
    {"created_at", "updated_at", "last_heartbeat", "registered_at",
     "expires_at", "changed_at"}
)


def now_epoch() -> int:
    """The current time as epoch seconds (UTC) — the value stored in
    every timestamp column. The app passes it as a parameter; no SQL
    time function is used."""
    return int(time.time())


def epoch_to_iso(value: Any) -> str | None:
    """An epoch-seconds value (or a datetime, for rows read before the
    conversion) as an ISO string, for display / tool results. None stays None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()


def iso_to_epoch(value: Any) -> int | None:
    """An ISO timestamp string (or a datetime, or an epoch int already)
    as epoch seconds. A naive timestamp is read as UTC."""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value).strip())
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def parse_json(value: Any) -> Any:
    """Parse a JSON TEXT column value. Idempotent: an already-parsed
    value (list/dict/number) passes through unchanged."""
    if isinstance(value, str):
        return json.loads(value)
    return value


def parse_json_fields(row: dict[str, Any] | None, *fields: str) -> dict[str, Any] | None:
    """Parse the named JSON TEXT columns of a fetched row, in place.
    A missing / NULL field is left alone. Returns the row (or None)."""
    if row is None:
        return None
    for field in fields:
        if field in row and row[field] is not None:
            row[field] = parse_json(row[field])
    return row


def json_text(value: Any) -> str:
    """Serialize a value for a JSON TEXT column."""
    return json.dumps(value)


def serialise_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Make a DB row JSON-serializable: datetimes -> ISO strings, epoch
    ints in timestamp columns -> ISO strings. Other values pass through."""
    if row is None:
        return None
    out: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, datetime):
            out[key] = value.isoformat()
        elif key in EPOCH_FIELDS and isinstance(value, int):
            out[key] = epoch_to_iso(value)
        else:
            out[key] = value
    return out



class Engine(Protocol):
    """The port the application talks to. One implementation per engine."""

    def execute(self, query: str, params: Sequence[Any] | None = None) -> int:
        """Run a statement; return the row count."""
        ...

    def fetchone(self, query: str, params: Sequence[Any] | None = None) -> dict[str, Any] | None:
        """Run a query; return one row as a dict, or None."""
        ...

    def fetchall(self, query: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        """Run a query; return all rows as dicts."""
        ...

    @contextmanager
    def transaction(self) -> Iterator["Engine"]:
        """Run the block in one transaction (commit on success, rollback on error)."""
        ...

    def health(self) -> dict[str, Any]:
        """Cheap liveness probe. Returns at least {"ok": bool}."""
        ...

    def close(self) -> None:
        """Release the connection."""
        ...


class PostgresEngine:
    """Postgres implementation of the Engine port (psycopg v3)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._conn = psycopg.connect(dsn, row_factory=dict_row, autocommit=True)

    def execute(self, query: str, params: Sequence[Any] | None = None) -> int:
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            return cur.rowcount

    def fetchone(self, query: str, params: Sequence[Any] | None = None) -> dict[str, Any] | None:
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            row = cur.fetchone()
            return dict(row) if row is not None else None

    def fetchall(self, query: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            return [dict(row) for row in cur.fetchall()]

    @contextmanager
    def transaction(self) -> Iterator["Engine"]:
        # psycopg in autocommit mode: run the block in an explicit transaction.
        with self._conn.cursor() as cur:
            cur.execute("BEGIN")
        try:
            yield self
        except BaseException:
            with self._conn.cursor() as cur:
                cur.execute("ROLLBACK")
            raise
        else:
            with self._conn.cursor() as cur:
                cur.execute("COMMIT")

    def health(self) -> dict[str, Any]:
        try:
            row = self.fetchone("SELECT 1 AS ok, version() AS version")
            return {"ok": True, "engine": "postgres", "version": (row or {}).get("version", "")}
        except Exception as exc:  # noqa: BLE001 — health must not raise
            return {"ok": False, "engine": "postgres", "error": str(exc)}

    def close(self) -> None:
        self._conn.close()


def connect(dsn: str) -> Engine:
    """Open an engine for the given DSN (Postgres today)."""
    return PostgresEngine(dsn)
