"""The daemon log — `daemon.log` in the run dir, streamed by `logs`.

The daemon used to run logless (boot printed start/stop only; heartbeat
jobs were silent), so a detached daemon gave the operator nothing to
read when a spawn notice was not consumed or the version gate closed.
Now the daemon writes one line per lifecycle / heartbeat-job event and
errors with tracebacks to a capped rotating file in the run dir, and
`workflow-app logs [--follow] [--lines N]` tails / streams it,
kubectl-style.

Rotation is capped (1 MiB x 3 backups) so the file cannot grow
unbounded. All paths are plain pathlib — no POSIX-only calls, so the
same code runs on Windows.
"""

from __future__ import annotations

import logging
import logging.handlers
import time
from pathlib import Path
from typing import Callable

LOG_FILENAME = "daemon.log"
LOG_MAX_BYTES = 1024 * 1024
LOG_BACKUP_COUNT = 3

_FORMATTER = logging.Formatter(
    "%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S%z"
)


def daemon_log_path(run_dir: str | Path) -> Path:
    """Where the daemon log lives for a run dir."""
    return Path(run_dir) / LOG_FILENAME


def setup_daemon_log(run_dir: str | Path) -> tuple[logging.Logger, Path]:
    """Attach the rotating file handler for this run dir; return
    (logger, path). Idempotent per path: re-setup for the same file
    reuses the handler instead of stacking duplicates."""
    path = daemon_log_path(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("workflow_app.daemon")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in logger.handlers:
        if isinstance(handler, logging.handlers.RotatingFileHandler) and (
            Path(handler.baseFilename) == path.resolve()
        ):
            return logger, path
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(_FORMATTER)
    logger.addHandler(handler)
    return logger, path


def read_log_tail(path: str | Path, lines: int) -> list[str]:
    """The last `lines` lines of the log file (all of it when shorter).
    Raises FileNotFoundError when the log does not exist yet."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    all_lines = text.splitlines()
    if lines <= 0:
        return []
    return all_lines[-lines:]


def follow_log(
    path: str | Path,
    emit: Callable[[str], None],
    poll_seconds: float = 0.5,
    max_idle_polls: int | None = None,
) -> None:
    """Stream new log lines to `emit` as they are appended, until
    KeyboardInterrupt (the CLI's Ctrl-C) or, for tests, until
    `max_idle_polls` consecutive polls find nothing new.

    Starts at end-of-file (the caller prints the tail first, like
    kubectl). Rotation / truncation (file shrinks or is replaced) is
    handled by reopening from the start. A missing file raises
    FileNotFoundError up front; a file deleted mid-follow is waited
    for, since rotation briefly renames it away on some platforms.
    """
    log_path = Path(path)
    if not log_path.is_file():
        raise FileNotFoundError(f"no daemon log at {log_path}")
    handle = log_path.open("r", encoding="utf-8", errors="replace")
    try:
        handle.seek(0, 2)  # end: tail already printed by the caller
        idle = 0
        while True:
            line = handle.readline()
            if line:
                emit(line.rstrip("\n"))
                idle = 0
                continue
            # Nothing new: check for rotation/truncation before waiting.
            try:
                size = log_path.stat().st_size
            except OSError:
                size = None  # mid-rotation rename; wait for it to return
            if size is not None and size < handle.tell():
                handle.close()
                handle = log_path.open("r", encoding="utf-8", errors="replace")
                continue
            idle += 1
            if max_idle_polls is not None and idle >= max_idle_polls:
                return
            time.sleep(poll_seconds)
    finally:
        handle.close()
