"""Configuration for the v7 workflow app.

Loaded from the environment, with defaults for a local dev install. Nothing
here is a secret: the DB DSN comes from WORKFLOW_DB_DSN (or the individual
WORKFLOW_DB_* parts) and must never be committed to the repo.

Ladder constants are the v6 values (core-spec): HOT 3 / WATCH 10 / IDLE_CAP 30
minutes, BACKOFF_AFTER 3, STALE_AFTER 30, CHALLENGE_WINDOW 20, LOCK_STALE 3600s.
They are tunable live via load_config (Phase 3); these are the defaults.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from workflow_app import __version__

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
    # database/role are created by the setup (see README). Override with
    # WORKFLOW_DB_DSN, e.g. postgresql://workflow@localhost:5432/workflow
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
    # the daemon's spawn-consumer polls pending spawn notices.
    harness: str = "codex"
    spawn_poll_seconds: float = 5.0


def load_config() -> Config:
    """Load the config from the environment."""
    return Config(
        db_dsn=os.environ.get("WORKFLOW_DB_DSN", Config.db_dsn),
        board_host=os.environ.get("WORKFLOW_BOARD_HOST", Config.board_host),
        board_port=int(os.environ.get("WORKFLOW_BOARD_PORT", Config.board_port)),
        mcp_port=int(os.environ.get("WORKFLOW_MCP_PORT", Config.mcp_port)),
        run_dir=os.environ.get("WORKFLOW_RUN_DIR", Config.run_dir),
        harness=os.environ.get("WORKFLOW_HARNESS", Config.harness),
        spawn_poll_seconds=float(
            os.environ.get("WORKFLOW_SPAWN_POLL_SECONDS", Config.spawn_poll_seconds)
        ),
    )
