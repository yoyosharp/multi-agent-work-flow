"""Configuration for the v7 workflow app.

Loaded from a `.env` file in the app folder, then the environment — an
environment variable set in the shell wins over the same key in `.env`.
Nothing here is a secret to the app, but the DSN is one: the `.env` file
holds the DB credentials, so it is gitignored and must never be committed
to the repo. Only `WORKFLOW_*` keys and the DB connection parts
(`db_url`, `db_username`, `db_password`) are read from `.env`.
`WORKFLOW_DOTENV_PATH` overrides the `.env` location (tests use it).

Ladder constants are the v6 values (core-spec): HOT 3 / WATCH 10 / IDLE_CAP 30
minutes, BACKOFF_AFTER 3, STALE_AFTER 30, CHALLENGE_WINDOW 20, LOCK_STALE 3600s.
They are tunable live via load_config (Phase 3); these are the defaults.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from workflow_app import __version__

# Ladder / liveness constants (v6 values, carried over).
HOT = 3
WATCH = 10
IDLE_CAP_MINUTES = 30
BACKOFF_AFTER = 3
STALE_AFTER = 30
CHALLENGE_WINDOW = 20
LOCK_STALE_SECONDS = 3600

# The .env file lives next to the package (the app folder: the directory
# holding pyproject.toml). It is read once, at load_config() time.
DOTENV_PATH = Path(__file__).resolve().parent.parent.parent / ".env"


def _parse_dotenv(path: Path) -> dict[str, str]:
    """Parse a minimal .env file: KEY=VALUE lines, # comments, optional
    `export ` prefix, single/double quotes stripped. No variable
    expansion, no inline comments — keep it predictable. Returns {} when
    the file is absent."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


# The DB connection parts (v7.0.2): the primary way to declare the DB
# connection in .env (or the environment). db_url is host:port/database,
# e.g. localhost:5432/workflow; the app builds the DSN from them.
# WORKFLOW_DB_DSN stays as a fallback when the parts are absent, so
# existing .env files keep working. These keys are not WORKFLOW_*
# prefixed, but they are the only other keys the loader reads.
DB_DSN_PART_KEYS = ("db_url", "db_username", "db_password")


def load_dotenv(path: Path = DOTENV_PATH) -> dict[str, str]:
    """Load WORKFLOW_* keys (and the db_url / db_username / db_password
    parts) from the .env file into the process environment — only keys
    not already set (the shell wins). Returns the keys it set, so
    callers/tests can see what came from the file."""
    applied: dict[str, str] = {}
    for key, value in _parse_dotenv(path).items():
        if not key.startswith("WORKFLOW_") and key not in DB_DSN_PART_KEYS:
            continue
        if key not in os.environ:
            os.environ[key] = value
            applied[key] = value
    return applied


def _dotenv_path() -> Path:
    """The .env file to read/write: WORKFLOW_DOTENV_PATH overrides the
    app-folder default (tests use it to avoid touching the real file)."""
    return Path(os.environ.get("WORKFLOW_DOTENV_PATH", str(DOTENV_PATH)))


def write_dotenv_values(path: Path, values: dict[str, str]) -> list[str]:
    """Write KEY=VALUE pairs into the .env file (creating it if absent):
    a line for an existing key is replaced in place, a new key is
    appended; every other line (comments, other keys) is kept verbatim.
    Only WORKFLOW_* keys and the db_url / db_username / db_password
    parts are written — anything else raises ValueError.
    Returns the keys written."""
    for key in values:
        if not key.startswith("WORKFLOW_") and key not in DB_DSN_PART_KEYS:
            raise ValueError(
                "only WORKFLOW_* keys (and db_url, db_username, db_password) "
                f"go in the .env file: {key!r}"
            )
    lines: list[str] = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8").splitlines()
    remaining = dict(values)
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        key = None
        if stripped and not stripped.startswith("#"):
            body = stripped[len("export "):].strip() if stripped.startswith("export ") else stripped
            if "=" in body:
                key = body.split("=", 1)[0].strip()
        if key in remaining:
            out.append(f"{key}={remaining.pop(key)}")
        else:
            out.append(line)
    for key, value in remaining.items():
        out.append(f"{key}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return list(values)

# Ladder / liveness constants (v6 values, carried over).
HOT = 3
WATCH = 10
IDLE_CAP_MINUTES = 30
BACKOFF_AFTER = 3
STALE_AFTER = 30
CHALLENGE_WINDOW = 20
LOCK_STALE_SECONDS = 3600


@dataclass(frozen=True)
class Config:
    """Effective configuration for one app process."""

    app_version: str = __version__
    # DB connection. Default is a local Postgres on the standard port; the
    # database/role are created by the setup (see README). Declare it with
    # the db_url / db_username / db_password parts in the .env file or the
    # environment (the primary way), or with WORKFLOW_DB_DSN as a fallback,
    # e.g. postgresql://workflow@localhost:5432/workflow
    db_dsn: str = "postgresql://workflow@localhost:5432/workflow"
    # Board / HTTP bind. The board serves 127.0.0.1 only (v6 serve-mode rule).
    board_host: str = "127.0.0.1"
    board_port: int = 8791
    # MCP over streamable HTTP (the daemon's shape). 127.0.0.1 only, like the board.
    mcp_port: int = 8792
    # Where the daemon records its pid and run state (local, per node).
    run_dir: str = os.path.expanduser("~/.workflow-app")
    # Ladder constants (defaults; load_config may override them live).
    hot: int = HOT
    watch: int = WATCH
    idle_cap_minutes: int = IDLE_CAP_MINUTES
    backoff_after: int = BACKOFF_AFTER
    stale_after: int = STALE_AFTER
    challenge_window: int = CHALLENGE_WINDOW
    lock_stale_seconds: int = LOCK_STALE_SECONDS
    # Spawn (Phase 7): which harness this node spawns with, and how often
    # the daemon's single heartbeat loop runs (design §2.5: one thread,
    # one interval — MCP version check, wake checks, spawn consumption).
    harness: str = "codex"
    spawn_poll_seconds: float = 5.0


def _build_db_dsn() -> str:
    """The DB DSN: built from the db_url / db_username / db_password
    parts when they are set (the primary way — the user declares the
    three keys in .env), else the WORKFLOW_DB_DSN fallback (existing
    .env files keep working). db_url is host:port/database, e.g.
    localhost:5432/workflow. The password is percent-encoded (it may
    contain @ : / ? #) and omitted when empty (trust auth). Setting only
    one of db_url / db_username is a user error — fail closed instead
    of silently falling back to the DSN."""
    url = os.environ.get("db_url", "").strip()
    user = os.environ.get("db_username", "").strip()
    password = os.environ.get("db_password", "")
    if url and user:
        auth = quote(user, safe="")
        if password:
            auth += f":{quote(password, safe='')}"
        return f"postgresql://{auth}@{url}"
    if url or user:
        raise ValueError(
            "db_url and db_username must be set together (and db_password "
            "with them when the database needs one); set both, or use "
            "WORKFLOW_DB_DSN instead"
        )
    return os.environ.get("WORKFLOW_DB_DSN", Config.db_dsn)


def load_config() -> Config:
    """Load the config: the .env file first, then the environment (the
    shell wins over the file for the same key)."""
    load_dotenv(_dotenv_path())
    return Config(
        db_dsn=_build_db_dsn(),
        board_host=os.environ.get("WORKFLOW_BOARD_HOST", Config.board_host),
        board_port=int(os.environ.get("WORKFLOW_BOARD_PORT", Config.board_port)),
        mcp_port=int(os.environ.get("WORKFLOW_MCP_PORT", Config.mcp_port)),
        run_dir=os.environ.get("WORKFLOW_RUN_DIR", Config.run_dir),
        harness=os.environ.get("WORKFLOW_HARNESS", Config.harness),
        spawn_poll_seconds=float(
            os.environ.get("WORKFLOW_SPAWN_POLL_SECONDS", Config.spawn_poll_seconds)
        ),
    )
