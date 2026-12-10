"""The daemon — the v7 application runs all the time (decision: daemon).

The daemon owns the process lifecycle: it connects to the DB, applies pending
migrations, records its pid, and runs until asked to stop. The work it does
(the MCP server, the change feed, the scheduler, the board) lands phase by
phase; Phase 0 is the lifecycle only — connect, migrate, wait for shutdown,
exit cleanly. Phase 2 adds the MCP server over streamable HTTP, served in a
thread on 127.0.0.1 (config.mcp_port); the board lands in Phase 5.

Shutdown is fire-and-forget (v6 rule, carried over): signal the live process
only, no end-state verification. The daemon records its pid in the run dir so
`workflow-app shutdown` can find it.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from pathlib import Path

from workflow_app.config import Config, load_config
from workflow_app.db import Engine, connect
from workflow_app.update import apply_migrations

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"


class Daemon:
    """A running app process. Phase 2: lifecycle + MCP server over HTTP."""

    def __init__(self, config: Config | None = None) -> None:
        self.config = config or load_config()
        self.engine: Engine | None = None
        self._stop = threading.Event()
        self._pidfile: Path | None = None

    @property
    def pidfile(self) -> Path:
        run_dir = Path(self.config.run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_dir / "daemon.pid"

    def start(self, migrations_dir: Path | None = None) -> list[str]:
        """Connect, apply pending migrations, record the pid. Returns applied migrations."""
        self.engine = connect(self.config.db_dsn)
        applied = apply_migrations(self.engine, migrations_dir or DEFAULT_MIGRATIONS_DIR)
        self._pidfile = self.pidfile
        self._pidfile.write_text(str(os.getpid()), encoding="utf-8")
        return applied

    def run(self) -> None:
        """Serve MCP over streamable HTTP, the board, and the spawn consumer,
        then wait until stopped.

        The MCP server, the board, and the spawn consumer each run in a
        daemon thread (the first two block inside anyio / serve_forever);
        the process exits when the stop event is set and run() returns.
        """
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self._stop.set())
        mcp_thread = threading.Thread(target=self._serve_mcp, name="mcp-server", daemon=True)
        mcp_thread.start()
        board_thread = threading.Thread(target=self._serve_board, name="board", daemon=True)
        board_thread.start()
        spawn_thread = threading.Thread(target=self._consume_spawns, name="spawn-consumer", daemon=True)
        spawn_thread.start()
        while not self._stop.wait(timeout=1.0):
            time.sleep(0.01)

    def _consume_spawns(self) -> None:
        """Poll pending spawn notices and spawn them via the node's harness
        adapter (Phase 7). A DB outage does not kill the loop."""
        from workflow_app.adapters import spawn_consumer_loop

        spawn_consumer_loop(
            lambda: connect(self.config.db_dsn),
            self.config.harness,
            str(Path(self.config.run_dir) / "spawns"),
            self.config.spawn_poll_seconds,
            self._stop,
        )

    def _serve_mcp(self) -> None:
        from workflow_app.mcp_server import serve_http

        serve_http(self.config)

    def _serve_board(self) -> None:
        from workflow_app.board import serve_board

        serve_board(self.config)

    def stop(self) -> None:
        """Stop cleanly: close the DB, remove the pidfile."""
        self._stop.set()
        if self.engine is not None:
            self.engine.close()
            self.engine = None
        if self._pidfile is not None and self._pidfile.exists():
            self._pidfile.unlink()
            self._pidfile = None


def is_daemon_running(config: Config | None = None) -> bool:
    """True when the daemon is running: the pidfile exists and its pid is
    alive. A stale pidfile (a dead pid) means the daemon is not running.
    Used by `migrate`'s fail-fast tree (the app must be stopped for the
    quiet migration window)."""
    cfg = config or load_config()
    pidfile = Path(cfg.run_dir) / "daemon.pid"
    if not pidfile.exists():
        return False
    try:
        pid = int(pidfile.read_text(encoding="utf-8").strip())
    except ValueError:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # the pid exists but is not ours — treat as running
    return True


def shutdown_daemon(config: Config | None = None) -> bool:
    """Send SIGTERM to the recorded daemon pid. Returns True if one was signalled."""
    cfg = config or load_config()
    pidfile = Path(cfg.run_dir) / "daemon.pid"
    if not pidfile.exists():
        return False
    try:
        pid = int(pidfile.read_text(encoding="utf-8").strip())
    except ValueError:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pidfile.unlink(missing_ok=True)
        return False
    return True
