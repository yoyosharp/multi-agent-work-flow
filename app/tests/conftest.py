"""Collection-time refuse-unless-scratch guard (v7.0.4 fix, tightened
2027-01-01).

The suite includes destructive schema fixtures (the migration-chain test
drops and re-creates the schema). Run bare in the app folder on a machine
with a real `.env`, the db_url / db_username / db_password parts are the
primary DSN form and override any scratch WORKFLOW_DB_DSN — the fixtures
would wipe the real DB. This guard resolves the effective DSN the way
the app does (env parts, .env, WORKFLOW_DB_DSN precedence as in
workflow_app.config) and refuses collection unless:

- WORKFLOW_ALLOW_REAL_DB_TESTS=1 (the operator explicitly accepts it), or
- the effective DSN's database is exactly the scratch DB
  ``workflow_selftest`` (the shape `workflow-app selftest` sets, with
  the parts popped and the dotenv path pointed at an absent file).
  The database NAME is checked, not a "selftest" substring anywhere in
  the DSN — a live DSN with selftest in the user/host/query is refused.

Everything else refuses, including:

- a bare shell WORKFLOW_DB_DSN pointing at a non-scratch database
  (previously trusted as operator intent; a shell DSN is exactly how a
  live DSN leaks into a test run, so it is no longer trusted), and
- no config at all: the dev default DSN is
  ``postgresql://workflow@localhost:5432/workflow``, which is precisely
  the shape of a real local deployment — "nothing configured" does not
  mean "nothing real to wipe".
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote, unquote, urlsplit

import pytest

from workflow_app import config as _config

SCRATCH_DB_NAME = "workflow_selftest"


def _effective_dsn() -> str:
    """Effective DSN resolved as the app resolves it, without mutating
    os.environ: the shell wins over the .env file for the same key; the
    db parts are the primary form and WORKFLOW_DB_DSN is the fallback.
    Partial db parts fail closed (empty DSN, which the guard refuses)."""
    dotenv_path = _config._dotenv_path()
    file_values = _config._parse_dotenv(dotenv_path)
    merged: dict[str, object] = {}
    for source in (file_values, os.environ):
        for key, value in source.items():
            merged[key.lower()] = value
    url = (merged.get("db_url") or "").strip()
    user = (merged.get("db_username") or "").strip()
    password = merged.get("db_password") or ""
    if url and user:
        auth = quote(user, safe="")
        if password:
            auth += f":{quote(password, safe='')}"
        return f"postgresql://{auth}@{url}"
    if url or user:
        # Partial parts: the app fails closed; so does the guard.
        return ""
    return str(merged.get("workflow_db_dsn") or _config.Config.db_dsn)


def _database_name(dsn: str) -> str | None:
    """The database name a DSN points at, or None when unparseable.

    URL DSNs: the path segment (query preserved separately, so a socket
    DSN ``.../workflow_selftest?host=<dir>`` reads correctly). Keyword
    DSNs: the ``dbname=`` value.
    """
    if not dsn:
        return None
    parts = urlsplit(dsn)
    if parts.scheme:
        name = unquote(parts.path).strip("/")
        return name or None
    match = re.search(r"(?:^|\s)dbname=(?:'([^']*)'|(\S+))", dsn)
    if match:
        return match.group(1) or match.group(2)
    return None


def _guard_refusal(dsn: str, allow_real: bool) -> str | None:
    """None when the suite may run against ``dsn``, else the refusal
    reason. Pure decision function (unit-tested via subprocess
    collection in test_v704_fix / test_v706_fix7)."""
    if allow_real:
        return None
    name = _database_name(dsn)
    if name == SCRATCH_DB_NAME:
        return None
    shown = f"database {name!r}" if name else "an unparseable/partial DSN"
    return (
        "refusing to run the test suite against a non-scratch database "
        f"({shown}): the suite's schema fixtures are destructive, and "
        "neither a bare WORKFLOW_DB_DSN nor the default DSN is trusted "
        "as disposable. Run `workflow-app selftest` (scratch DB "
        f"{SCRATCH_DB_NAME}), or set WORKFLOW_ALLOW_REAL_DB_TESTS=1 if "
        "this database is disposable."
    )


def _refuse_unless_scratch() -> None:
    refusal = _guard_refusal(
        _effective_dsn(),
        os.environ.get("WORKFLOW_ALLOW_REAL_DB_TESTS") == "1",
    )
    if refusal is not None:
        raise pytest.UsageError(refusal)


_refuse_unless_scratch()
