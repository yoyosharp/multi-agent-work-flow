"""The daemon — the v7 application runs all the time (decision: daemon).

The daemon owns the process lifecycle: it connects to the DB, applies pending
migrations, records its pid, and runs until asked to stop. The work it does
(the MCP server, the change feed, the scheduler, the board) lands phase by
phase; Phase 0 is the lifecycle only — connect, migrate, wait for shutdown,
exit cleanly.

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
from workflow_app.migrate import apply_migrations

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"


class Daemon:
    """A running app process. Phase 0: lifecycle only."""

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
        """Wait until stopped. The MCP server / change feed / scheduler plug in here."""
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self._stop.set())
        while not self._stop.wait(timeout=1.0):
            time.sleep(0.01)

    def stop(self) -> None:
        """Stop cleanly: close the DB, remove the pidfile."""
        self._stop.set()
        if self.engine is not None:
            self.engine.close()
            self.engine = None
        if self._pidfile is not None and self._pidfile.exists():
            self._pidfile.unlink()
            self._pidfile = None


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
