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

import logging
import os
import signal
import socket
import threading
import time
from pathlib import Path

from workflow_app.config import Config, load_config
from workflow_app.daemon_log import daemon_log_path, setup_daemon_log
from workflow_app.db import Engine, connect, use_actor
from workflow_app.roles import pid_alive, terminate_process_tree
from workflow_app.update import apply_migrations

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"


def heartbeat_loop(
    engine_factory, harness: str, log_dir: str, poll_seconds: float, stop_event,
    node_id: str | None = None, logger: logging.Logger | None = None,
) -> None:
    """The daemon's single heartbeat loop (design §2.5): the only periodic
    DB poller — one thread, one interval. Jobs run in order each cycle:
    (1) MCP version check, (2) Codex queue wake (push a wake message
    into live Codex sessions with pending work — Codex has no
    in-session scheduler; Claude agents keep the wake-gate ladder),
    (3) consume this node's pending spawn notices, (4) ON_STALE
    marking (design §5.8), (5) dead-agent clear (agents rows stale
    beyond ladder.stale_after, guarded — see stale.clear_dead_agents),
    (6) token-usage collection (byte-capped
    drain, so a backlog first-ingest cannot block spawns). All future periodic work goes into this same
    loop. Runs until stop_event is set; a DB outage does not kill the
    loop."""
    from workflow_app.adapters import consume_spawn_notices
    from workflow_app.mcp_server import check_mcp_version
    from workflow_app.stale import clear_dead_agents, mark_stale_tasks

    log = logger or logging.getLogger("workflow_app.daemon")
    gate_open: bool | None = None  # last logged version-gate state
    while not stop_event.wait(timeout=poll_seconds):
        try:
            engine = engine_factory()
            try:
                # (1) MCP version check: close the gate when this node's
                # app version is behind the version recorded in the DB.
                # Log state changes only — a line per cycle would bury
                # the events that matter.
                check = check_mcp_version(engine)
                if check.get("checked") and check.get("gate_open") != gate_open:
                    gate_open = check.get("gate_open")
                    if gate_open:
                        log.info(
                            "version gate open: server %s, DB %s",
                            check.get("server_version"), check.get("db_version"),
                        )
                    else:
                        log.warning(
                            "version gate CLOSED: server %s behind DB %s"
                            " — MCP refuses to serve until the app is updated",
                            check.get("server_version"), check.get("db_version"),
                        )
                # (2) Codex queue wake: queue a wake message into each
                # live Codex session on this node with pending work
                # (event-driven: once per pending-signature change,
                # failures retried capped; logged, never fatal).
                try:
                    from workflow_app.codex_wake import queue_codex_wakes
                    queue_codex_wakes(engine, node_id, logger=log)
                except Exception:  # noqa: BLE001 — never kill the loop
                    log.exception("codex queue wake failed (loop continues)")
                # (3) Consume this node's pending spawn notices.
                for result in consume_spawn_notices(engine, harness, log_dir, node_id):
                    if result.get("spawned"):
                        log.info(
                            "spawn notice %s consumed: task %s phase %s pid %s",
                            result.get("notice_id"), result.get("task_id"),
                            result.get("phase"), result.get("pid"),
                        )
                    elif result.get("skipped") == "backoff":
                        pass  # backoff window: silent, not a failure
                    else:
                        log.warning(
                            "spawn notice %s failed: task %s phase %s: %s (%s)",
                            result.get("notice_id"), result.get("task_id"),
                            result.get("phase"), result.get("error"),
                            "dead-lettered" if result.get("dead_letter")
                            else "cancelled" if result.get("cancelled")
                            else f"retry {result.get('attempts')} with backoff",
                        )
                # (4) ON_STALE marking: park idle non-final tasks
                # (conditional, idempotent across nodes).
                use_actor("system")
                for task_id in mark_stale_tasks(engine):
                    log.info("task parked ON_STALE: %s", task_id)
                # (5) Dead-agent clear: delete agents rows stale beyond
                # ladder.stale_after (guarded: no holding claim, task
                # not WAITING_FOR_REVIEW, not helper, node not paused,
                # local harness process not alive; conditional +
                # idempotent across nodes).
                try:
                    for agent_id in clear_dead_agents(engine, node_id=node_id):
                        log.info("dead agent cleared: %s", agent_id)
                except Exception:  # noqa: BLE001 — never kill the loop
                    log.exception("dead-agent clear failed (loop continues)")
                # (6) Token-usage collection from harness transcripts.
                if node_id:
                    try:
                        from workflow_app.tokens import (
                            HEARTBEAT_BYTE_CAP, collect_tokens)
                        collected = collect_tokens(
                            engine, node_id, byte_cap=HEARTBEAT_BYTE_CAP)
                        if collected["files_ingested"] or collected["errors"]:
                            log.info(
                                "token collection: ingested %s file(s), "
                                "%s row(s), deferred %s, errors %s",
                                collected["files_ingested"],
                                collected["rows_upserted"],
                                collected["files_deferred"],
                                collected["errors"] or "none",
                            )
                    except Exception:  # noqa: BLE001 — never kill the loop
                        log.exception("token collection failed (loop continues)")
            finally:
                engine.close()
        except Exception:  # noqa: BLE001 — the loop must not die on a DB outage
            log.exception("heartbeat cycle failed (loop continues)")
            continue


class Daemon:
    """A running app process. Phase 2: lifecycle + MCP server over HTTP."""

    def __init__(self, config: Config | None = None) -> None:
        self.config = config or load_config()
        self.engine: Engine | None = None
        self._stop = threading.Event()
        self._pidfile: Path | None = None
        self.logger: logging.Logger | None = None
        self.log_path: Path = daemon_log_path(self.config.run_dir)

    @property
    def pidfile(self) -> Path:
        run_dir = Path(self.config.run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_dir / "daemon.pid"

    def start(self, migrations_dir: Path | None = None) -> list[str]:
        """Connect, apply pending migrations, record the pid. Returns applied migrations."""
        self.logger, self.log_path = setup_daemon_log(self.config.run_dir)
        self.engine = connect(self.config.db_dsn)
        applied = apply_migrations(self.engine, migrations_dir or DEFAULT_MIGRATIONS_DIR)
        self._pidfile = self.pidfile
        self._pidfile.write_text(str(os.getpid()), encoding="utf-8")
        self.logger.info(
            "daemon boot: pid %s, migrations applied: %s",
            os.getpid(), ", ".join(applied) if applied else "none pending",
        )
        # Boot-time adapter exec check (fail-fast): a missing harness
        # exec is a board-visible spawn_unavailable notice at boot,
        # not 1,492 zombie spawn retries.
        try:
            from workflow_app.adapters import check_spawn_exec

            node_id_file = Path(self.config.run_dir) / "node_id"
            node_id = (
                node_id_file.read_text(encoding="utf-8").strip()
                if node_id_file.is_file() else None
            )
            check = check_spawn_exec(self.engine, self.config.harness, node_id)
            if check["available"]:
                self.logger.info("spawn exec check: %s", check["message"])
            else:
                self.logger.warning("spawn exec check: %s", check["message"])
        except Exception:  # noqa: BLE001 — boot must not die on the check
            self.logger.exception("spawn exec check failed (boot continues)")
        return applied

    def run(self) -> None:
        """Serve MCP over streamable HTTP, the board, and the heartbeat
        loop, then wait until stopped.

        The MCP server and the board each run in a daemon thread (the first
        two block inside anyio / serve_forever); the heartbeat loop is the
        daemon's only periodic DB poller (design §2.5). The process exits
        when the stop event is set and run() returns.

        A server thread dying unexpectedly — e.g. a port collision that
        slipped past the boot pre-flight — is fatal: the daemon stops and
        run() raises DaemonBootError instead of lingering half-alive.
        """
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self._stop.set())
        errors: dict[str, BaseException] = {}

        def guarded(name: str, target) -> None:
            try:
                target()
            except BaseException as exc:  # noqa: BLE001 — the run loop decides
                errors[name] = exc
                self._stop.set()

        mcp_thread = threading.Thread(
            target=guarded, args=("mcp-server", self._serve_mcp),
            name="mcp-server", daemon=True)
        mcp_thread.start()
        board_thread = threading.Thread(
            target=guarded, args=("board", self._serve_board),
            name="board", daemon=True)
        board_thread.start()
        heartbeat_thread = threading.Thread(target=self._heartbeat, name="heartbeat", daemon=True)
        heartbeat_thread.start()
        if self.logger is not None:
            self.logger.info(
                "daemon serving: board 127.0.0.1:%s, MCP 127.0.0.1:%s,"
                " heartbeat every %ss",
                self.config.board_port, self.config.mcp_port,
                self.config.spawn_poll_seconds,
            )
        while not self._stop.wait(timeout=1.0):
            time.sleep(0.01)
            dead = [t.name for t in (mcp_thread, board_thread) if not t.is_alive()]
            if dead:
                errors.setdefault(
                    "server",
                    RuntimeError(f"server thread(s) died: {', '.join(dead)}"))
                if self.logger is not None:
                    self.logger.error(
                        "daemon stopping: server thread(s) died: %s", ", ".join(dead))
                self._stop.set()
        if errors:
            detail = "; ".join(f"{name}: {exc!r}" for name, exc in errors.items())
            if self.logger is not None:
                self.logger.error("daemon failed — %s", detail)
            raise DaemonBootError(f"a server thread failed — {detail}")

    def _heartbeat(self) -> None:
        """The single heartbeat loop: MCP version check, Codex queue
        wake, consume this node's spawn notices, ON_STALE marking
        (design §2.5, §5.8)."""
        node_id_file = Path(self.config.run_dir) / "node_id"
        node_id = (
            node_id_file.read_text(encoding="utf-8").strip()
            if node_id_file.is_file() else None
        )
        heartbeat_loop(
            lambda: connect(self.config.db_dsn),
            self.config.harness,
            str(Path(self.config.run_dir) / "spawns"),
            self.config.spawn_poll_seconds,
            self._stop,
            node_id,
            logger=self.logger,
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
        if self.logger is not None:
            self.logger.info("daemon stopped cleanly (pid %s)", os.getpid())
        if self.engine is not None:
            self.engine.close()
            self.engine = None
        if self._pidfile is not None and self._pidfile.exists():
            self._pidfile.unlink()
            self._pidfile = None


class DaemonBootError(RuntimeError):
    """A boot precondition failed (a daemon is already running, a port is
    already bound, or a server thread died). A refused boot must leave the
    running daemon untouched."""


def _port_free(host: str, port: int) -> bool:
    """True when a TCP listener can bind host:port right now.

    No SO_REUSEADDR on Windows: there it lets a second bind share a port
    that is already listening, so the probe must not set it. On POSIX it
    mirrors the servers' own bind (SO_REUSEADDR there only lets a bind
    pass a TIME_WAIT socket), so a just-stopped daemon's port is not
    falsely reported busy. The socket is closed immediately — nothing is
    served."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _read_pid(pidfile: Path) -> int | None:
    try:
        return int(pidfile.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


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
    return pid_alive(pid)


def boot_refusal(config: Config | None = None) -> str | None:
    """Why `workflow-app boot` must refuse here, or None when it may start.

    Two pre-flight checks, both before Daemon.start() touches the pidfile
    or the DB, so a refused boot never disturbs the running daemon: a live
    daemon already recorded in daemon.pid, and either port (board / MCP)
    already bound by any process (a daemon whose pidfile is gone, or
    something else)."""
    cfg = config or load_config()
    pidfile = Path(cfg.run_dir) / "daemon.pid"
    if is_daemon_running(cfg):
        pid = _read_pid(pidfile)
        return (
            f"the daemon is already running (pid {pid}, pidfile {pidfile}); "
            "stop it first with `workflow-app shutdown`"
        )
    for label, port in (("board", cfg.board_port), ("MCP", cfg.mcp_port)):
        if not _port_free(cfg.board_host, port):
            return (
                f"the {label} port {cfg.board_host}:{port} is already in use — "
                "another process is serving it (a daemon without a pidfile, "
                "or something else); stop it first with `workflow-app shutdown` "
                "or free the port"
            )
    return None


def shutdown_daemon(config: Config | None = None) -> bool:
    """Stop the recorded daemon pid. Returns True if one was signalled."""
    cfg = config or load_config()
    pidfile = Path(cfg.run_dir) / "daemon.pid"
    if not pidfile.exists():
        return False
    try:
        pid = int(pidfile.read_text(encoding="utf-8").strip())
    except ValueError:
        return False
    if not terminate_process_tree(pid):
        pidfile.unlink(missing_ok=True)
        return False
    return True
