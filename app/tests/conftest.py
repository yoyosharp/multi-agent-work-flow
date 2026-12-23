"""Collection-time refuse-unless-scratch guard (v7.0.4 fix).

The suite includes destructive schema fixtures (the migration-chain test
drops and re-creates the schema). Run bare in the app folder on a machine
with a real `.env`, the db_url / db_username / db_password parts are the
primary DSN form and override any scratch WORKFLOW_DB_DSN — the fixtures
would wipe the real DB. This guard resolves the effective DSN the way
the app does (env parts, .env, WORKFLOW_DB_DSN precedence as in
workflow_app.config) and refuses collection unless:

- WORKFLOW_ALLOW_REAL_DB_TESTS=1 (the operator explicitly accepts it), or
- the effective DSN is a scratch DB ("selftest" in the DSN — the shape
  `workflow-app selftest` sets, with the parts popped and the dotenv
  path pointed at an absent file), or
- no real deployment config is present at all (no db parts in the
  environment or the .env file, and no .env file): the dev default DSN,
  nothing real configured to wipe. A bare WORKFLOW_DB_DSN in the shell
  is the operator pointing the suite at a dev DB on purpose.

Anything else — a real .env, db parts in the environment — refuses.
"""

from __future__ import annotations

import os
from urllib.parse import quote

import pytest

from workflow_app import config as _config


def _effective_dsn() -> tuple[str, bool]:
    """(effective DSN, real-config-present) resolved as the app resolves
    it, without mutating os.environ: the shell wins over the .env file
    for the same key; the db parts are the primary form and
    WORKFLOW_DB_DSN is the fallback."""
    dotenv_path = _config._dotenv_path()
    file_values = _config._parse_dotenv(dotenv_path)
    merged: dict[str, object] = {}
    for source in (file_values, os.environ):
        for key, value in source.items():
            merged[key.lower()] = value
    url = (merged.get("db_url") or "").strip()
    user = (merged.get("db_username") or "").strip()
    password = merged.get("db_password") or ""
    parts_present = bool(url or user)
    real_config = parts_present or dotenv_path.is_file()
    if url and user:
        auth = quote(user, safe="")
        if password:
            auth += f":{quote(password, safe='')}"
        return f"postgresql://{auth}@{url}", real_config
    if parts_present:
        # Partial parts: the app fails closed; so does the guard.
        return "", real_config
    return merged.get("workflow_db_dsn", _config.Config.db_dsn), real_config


def _refuse_unless_scratch() -> None:
    if os.environ.get("WORKFLOW_ALLOW_REAL_DB_TESTS") == "1":
        return
    dsn, real_config = _effective_dsn()
    if "selftest" in dsn:
        return
    if not real_config:
        return
    db_part = dsn.rsplit("@", 1)[-1] if dsn else "(partial db_url/db_username parts)"
    raise pytest.UsageError(
        "refusing to run the test suite against a non-scratch database "
        f"({db_part}): a real .env / db_url parts are present, and the "
        "suite's schema fixtures are destructive. Run "
        "`workflow-app selftest` (scratch DB), or set "
        "WORKFLOW_ALLOW_REAL_DB_TESTS=1 if this database is disposable."
    )


_refuse_unless_scratch()
