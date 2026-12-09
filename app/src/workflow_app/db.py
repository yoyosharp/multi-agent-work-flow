"""DB connection adapter — the port between the app and the engine.

Design (§2.1): the app never talks to an engine directly; the engine is
swappable behind this port. Application code uses only the ``Engine`` protocol
below. The Postgres implementation is ``PostgresEngine`` (psycopg v3).

The engine is sync-first, central Postgres, hosted locally first (decision #2).
A future engine (e.g. a hosted Postgres elsewhere) is a new implementation of
this same port — no application code changes.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator, Protocol, Sequence

import psycopg
from psycopg.rows import dict_row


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
