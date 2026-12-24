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
     "expires_at", "changed_at", "last_action_at"}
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



# ---------------------------------------------------------------------------
# Audit columns (v7.0.4, design §5.9)
#
# Every table carries audit columns: mutating tables created_at /
# created_by / updated_at / updated_by, append-only tables created_at /
# created_by only. The write path is centralised here: PostgresEngine
# rewrites each single-statement INSERT / UPDATE on an audited table to
# fill the audit columns the statement did not set itself, so no call
# site can forget them and future writes inherit the rule. The actor is
# a context variable set at each public entry point (use_actor):
# agent id for plane/worker/helper/scoper writes, "human" for board
# actions, "system" for app-internal writes (heartbeat marker, seeds,
# migration, import). On insert updated_* = created_* (a supplied
# historical created_at, e.g. history import, is kept for both).
# Migrations run under suppress_audit(): their SQL is multi-statement
# and manages the columns itself.
# ---------------------------------------------------------------------------

import contextvars
import re

AUDIT_MUTATING_TABLES = frozenset({
    "projects", "nodes", "project_locations", "agent_roles", "forms",
    "transitions", "tasks", "claims", "notices", "inbox", "qa",
    "reviews", "artifacts", "agents", "decisions", "defect_ledger",
    "guard_policy", "routing_table", "config", "app_meta",
    "scenarios", "pending_items",  # build table (not in the DBML), mutating set
    "token_usage", "token_ingest_state", "slot_attempts", "slot_resolutions",
})
AUDIT_APPEND_ONLY_TABLES = frozenset({
    "worklog", "audit_trail", "metrics", "init_receipts",
    "import_receipts",  # build table (not in the DBML), append-only set
})

_audit_actor: contextvars.ContextVar[str] = contextvars.ContextVar(
    "workflow_audit_actor", default="system"
)
_audit_suppressed: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "workflow_audit_suppressed", default=False
)


def use_actor(actor: str | None) -> None:
    """Set the audit actor for writes in this context (entry points call
    this before writing; internal helpers inherit it)."""
    if actor:
        _audit_actor.set(str(actor))


def current_actor() -> str:
    return _audit_actor.get()


@contextmanager
def audit_actor(actor: str) -> Iterator[None]:
    token = _audit_actor.set(str(actor))
    try:
        yield
    finally:
        _audit_actor.reset(token)


@contextmanager
def suppress_audit() -> Iterator[None]:
    """Run writes without audit-column injection (schema migrations)."""
    token = _audit_suppressed.set(True)
    try:
        yield
    finally:
        _audit_suppressed.reset(token)


def _scan_sql(sql: str):
    """Yield (index, char, depth) outside single-quoted strings."""
    depth = 0
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            i += 1
            while i < len(sql):
                if sql[i] == "'":
                    if i + 1 < len(sql) and sql[i + 1] == "'":
                        i += 2
                        continue
                    break
                i += 1
            i += 1
            continue
        if ch == "(":
            yield i, ch, depth
            depth += 1
        elif ch == ")":
            depth -= 1
            yield i, ch, depth
        else:
            yield i, ch, depth
        i += 1


def _matching_paren(sql: str, open_idx: int) -> int | None:
    for i, ch, depth in _scan_sql(sql):
        if i > open_idx and ch == ")" and depth == 0:
            return i
    return None


def _find_keyword(sql: str, keyword: str, start: int = 0) -> int | None:
    """Index of a top-level (depth 0) keyword at/after start, or None."""
    pattern = re.compile(r"\b" + re.escape(keyword) + r"\b", re.IGNORECASE)
    top = {i for i, _ch, depth in _scan_sql(sql) if depth == 0}
    for match in pattern.finditer(sql, start):
        if match.start() in top:
            return match.start()
    return None


def _split_top_level(text: str) -> list[str]:
    parts, depth, start, i = [], 0, 0, 0
    while i < len(text):
        ch = text[i]
        if ch == "'":
            i += 1
            while i < len(text):
                if text[i] == "'":
                    if i + 1 < len(text) and text[i + 1] == "'":
                        i += 2
                        continue
                    break
                i += 1
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _placeholders(sql: str) -> int:
    """Count %s placeholders outside string literals (%% is an escape)."""
    count = 0
    i = 0
    while i < len(sql):
        if sql[i] == "'":
            i += 1
            while i < len(sql):
                if sql[i] == "'":
                    if i + 1 < len(sql) and sql[i + 1] == "'":
                        i += 2
                        continue
                    break
                i += 1
        elif sql.startswith("%%", i):
            i += 1
        elif sql.startswith("%s", i):
            count += 1
            i += 1
        i += 1
    return count


def apply_audit_columns(
    query: str, params: Sequence[Any] | None
) -> tuple[str, list[Any] | None]:
    """Fill missing audit columns on a single INSERT / UPDATE statement.

    Returns (query, params) unchanged for reads, multi-statement SQL
    (migrations), unaudited tables (schema_migrations), and statements
    whose shape is not recognised — the audit columns are nullable, so
    an unrecognised shape degrades to NULLs, never to a broken write.
    """
    if _audit_suppressed.get() or isinstance(params, dict):
        return query, params
    stripped = query.lstrip()
    if stripped.startswith("--") or ";" in stripped.rstrip().rstrip(";"):
        return query, params
    params_list = list(params) if params is not None else []
    actor = _audit_actor.get()
    now = now_epoch()
    # edits: (position in original sql, text to insert, values for its %s)
    edits: list[tuple[int, str, list[Any]]] = []

    insert = re.match(r"\s*INSERT\s+INTO\s+(\w+)\s*\(", query, re.IGNORECASE)
    if insert:
        table = insert.group(1).lower()
        if table in AUDIT_MUTATING_TABLES:
            wanted = ["created_at", "created_by", "updated_at", "updated_by"]
        elif table in AUDIT_APPEND_ONLY_TABLES:
            wanted = ["created_at", "created_by"]
        else:
            return query, params
        cols_open = query.index("(", insert.start())
        cols_close = _matching_paren(query, cols_open)
        if cols_close is None:
            return query, params
        cols = [c.strip().strip('"').lower()
                for c in _split_top_level(query[cols_open + 1:cols_close])]
        missing = [c for c in wanted if c not in cols]
        # Values the statement already supplies for created_* (kept for
        # updated_* so insert has updated_* = created_*).
        supplied: dict[str, Any] = {}
        rest = query[cols_close + 1:]
        values_kw = _find_keyword(query, "VALUES", cols_close)
        select_kw = _find_keyword(query, "SELECT", cols_close)
        source_end: int | None = None  # where appended value exprs go
        if values_kw is not None and (select_kw is None or values_kw < select_kw):
            tuple_open = query.find("(", values_kw)
            if tuple_open < 0:
                return query, params
            tuple_close = _matching_paren(query, tuple_open)
            if tuple_close is None:
                return query, params
            tokens = _split_top_level(query[tuple_open + 1:tuple_close])
            if len(tokens) != len(cols):
                return query, params
            seen = _placeholders(query[:tuple_open + 1])
            for col, token in zip(cols, tokens):
                if token.strip() == "%s" and seen < len(params_list):
                    supplied[col] = params_list[seen]
                seen += _placeholders(token)
            source_end = tuple_close
            # A second VALUES tuple is not rewritten (none in the app).
            tail = query[tuple_close + 1:].lstrip()
            if tail.startswith(","):
                return query, params
        elif select_kw is not None:
            exprs_end = None
            for kw in ("FROM", "WHERE", "ON"):
                pos = _find_keyword(query, kw, select_kw + 6)
                if pos is not None and (exprs_end is None or pos < exprs_end):
                    exprs_end = pos
            if exprs_end is None:
                exprs_end = len(query.rstrip().rstrip(";"))
            tokens = _split_top_level(query[select_kw + 6:exprs_end])
            if len(tokens) == len(cols):
                seen = _placeholders(query[:select_kw + 6])
                for col, token in zip(cols, tokens):
                    if token.strip() == "%s" and seen < len(params_list):
                        supplied[col] = params_list[seen]
                    seen += _placeholders(token)
            source_end = exprs_end
            # Append before FROM/WHERE: back over trailing whitespace.
            while source_end > 0 and query[source_end - 1] in " \t\r\n":
                source_end -= 1
        else:
            return query, params
        audit_values = {
            "created_at": supplied.get("created_at", now),
            "created_by": supplied.get("created_by", actor),
            "updated_at": supplied.get("updated_at", supplied.get("created_at", now)),
            "updated_by": supplied.get("updated_by", supplied.get("created_by", actor)),
        }
        if missing:
            edits.append((cols_close, ", " + ", ".join(missing), []))
            edits.append((source_end, ", " + ", ".join("%s" for _ in missing),
                          [audit_values[c] for c in missing]))
        # ON CONFLICT DO UPDATE: the update half also stamps updated_*.
        conflict = _find_keyword(query, "ON", cols_close)
        if conflict is not None and table in AUDIT_MUTATING_TABLES:
            do_update = re.search(r"\bDO\s+UPDATE\s+SET\b", query[conflict:],
                                  re.IGNORECASE)
            if do_update:
                set_part = query[conflict + do_update.end():]
                add = []
                if not re.search(r"\bupdated_at\s*=", set_part, re.IGNORECASE):
                    add.append(("updated_at", now))
                if not re.search(r"\bupdated_by\s*=", set_part, re.IGNORECASE):
                    add.append(("updated_by", actor))
                if add:
                    end = len(query.rstrip().rstrip(";"))
                    edits.append((end, ", " + ", ".join(f"{c} = %s" for c, _ in add),
                                  [v for _c, v in add]))
    else:
        update = re.match(r"\s*UPDATE\s+(\w+)\s+SET\b", query, re.IGNORECASE)
        if not update:
            return query, params
        table = update.group(1).lower()
        if table not in AUDIT_MUTATING_TABLES:
            return query, params
        where = _find_keyword(query, "WHERE", update.end())
        set_end = where if where is not None else len(query.rstrip().rstrip(";"))
        set_part = query[update.end():set_end]
        add = []
        if not re.search(r"\bupdated_at\s*=", set_part, re.IGNORECASE):
            add.append(("updated_at", now))
        if not re.search(r"\bupdated_by\s*=", set_part, re.IGNORECASE):
            add.append(("updated_by", actor))
        if not add:
            return query, params
        pos = set_end
        while pos > 0 and query[pos - 1] in " \t\r\n":
            pos -= 1
        edits.append((pos, ", " + ", ".join(f"{c} = %s" for c, _ in add),
                      [v for _c, v in add]))

    if not edits:
        return query, params
    # Apply edits right-to-left for the SQL text; insert parameter values
    # at the placeholder index each edit lands at (textual order).
    new_params = list(params_list)
    for pos, _text, values in sorted(edits, key=lambda e: e[0], reverse=True):
        if values:
            index = _placeholders(query[:pos])
            # Earlier (leftward) edits not yet applied to params when going
            # right-to-left: their placeholders sit before pos in the final
            # SQL but are inserted in later iterations at lower indexes,
            # which shifts these right — correct textual order.
            new_params[index:index] = values
    new_query = query
    for pos, text, _values in sorted(edits, key=lambda e: e[0], reverse=True):
        new_query = new_query[:pos] + text + new_query[pos:]
    if any(values for _pos, _text, values in edits):
        # The statement now carries parameters, so psycopg parses % in
        # it: escape literal % (e.g. LIKE 'test-%') that is not a
        # placeholder. Bare % could not have been a placeholder before
        # (psycopg would already have refused it with params present).
        new_query = re.sub(r"%(?![s%])", "%%", new_query)
    return new_query, new_params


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
        self._tx_depth = 0

    def execute(self, query: str, params: Sequence[Any] | None = None) -> int:
        query, params = apply_audit_columns(query, params)
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            return cur.rowcount

    def fetchone(self, query: str, params: Sequence[Any] | None = None) -> dict[str, Any] | None:
        query, params = apply_audit_columns(query, params)
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            row = cur.fetchone()
            return dict(row) if row is not None else None

    def fetchall(self, query: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        query, params = apply_audit_columns(query, params)
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            return [dict(row) for row in cur.fetchall()]

    @contextmanager
    def transaction(self) -> Iterator["Engine"]:
        # psycopg in autocommit mode: run the block in an explicit
        # transaction. Reentrant: nested blocks (e.g. a human touch
        # resuming a parked task inside fill_decision's transaction)
        # join the outer transaction; only the outermost block begins,
        # commits, or rolls back.
        if self._tx_depth > 0:
            self._tx_depth += 1
            try:
                yield self
            finally:
                self._tx_depth -= 1
            return
        with self._conn.cursor() as cur:
            cur.execute("BEGIN")
        self._tx_depth = 1
        try:
            yield self
        except BaseException:
            with self._conn.cursor() as cur:
                cur.execute("ROLLBACK")
            raise
        else:
            with self._conn.cursor() as cur:
                cur.execute("COMMIT")
        finally:
            self._tx_depth = 0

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
