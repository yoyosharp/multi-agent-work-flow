"""Regression: `boot` refuses to start a second daemon.

Before this guard a second `workflow-app boot` overwrote daemon.pid before
either port was tried, the MCP bind failed inside a thread (SystemExit is
ignored in threads, so the process kept running) and the board's
SO_REUSEADDR let it bind the same port on Windows — a zombie daemon that
`shutdown` then killed in place of the real one.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import signal
import socket

import pytest

from workflow_app import cli
from workflow_app.config import load_config
from workflow_app.daemon import Daemon, DaemonBootError, boot_refusal


def _free_ports(count: int = 2) -> list[int]:
    """Distinct free TCP ports: all sockets are bound before any closes."""
    socks = []
    ports = []
    for _ in range(count):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        ports.append(sock.getsockname()[1])
        socks.append(sock)
    for sock in socks:
        sock.close()
    return ports


def _config(tmp_path, board_port: int | None = None, mcp_port: int | None = None):
    ports = _free_ports(2)
    return dataclasses.replace(
        load_config(),
        run_dir=str(tmp_path),
        board_port=board_port if board_port is not None else ports[0],
        mcp_port=mcp_port if mcp_port is not None else ports[1],
    )


def test_boot_refusal_none_when_clear(tmp_path) -> None:
    assert boot_refusal(_config(tmp_path)) is None


def test_boot_refusal_when_daemon_already_running(tmp_path) -> None:
    cfg = _config(tmp_path)
    (tmp_path / "daemon.pid").write_text(str(os.getpid()), encoding="utf-8")
    refusal = boot_refusal(cfg)
    assert refusal is not None
    assert "already running" in refusal and str(os.getpid()) in refusal


def test_boot_refusal_when_port_busy(tmp_path) -> None:
    busy_port, free_port = _free_ports(2)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", busy_port))
    listener.listen(1)
    try:
        refusal = boot_refusal(
            _config(tmp_path, board_port=busy_port, mcp_port=free_port))
        assert refusal is not None
        assert "already in use" in refusal and str(busy_port) in refusal
    finally:
        listener.close()


def test_cmd_boot_refuses_second_boot_without_touching_pidfile(
        tmp_path, monkeypatch, capsys) -> None:
    cfg = _config(tmp_path)
    pidfile = tmp_path / "daemon.pid"
    pidfile.write_text(str(os.getpid()), encoding="utf-8")
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    rc = cli.cmd_boot(argparse.Namespace())
    assert rc == 1
    err = capsys.readouterr().err
    assert "boot: refused" in err and "already running" in err
    assert pidfile.read_text(encoding="utf-8") == str(os.getpid())


def test_run_fails_when_server_thread_dies(tmp_path, monkeypatch) -> None:
    daemon = Daemon(_config(tmp_path))

    def dying_mcp() -> None:
        raise SystemExit(3)

    monkeypatch.setattr(daemon, "_serve_mcp", dying_mcp)
    monkeypatch.setattr(daemon, "_serve_board", lambda: daemon._stop.wait(5))
    monkeypatch.setattr(daemon, "_heartbeat", lambda: daemon._stop.wait(5))
    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        with pytest.raises(DaemonBootError, match="mcp-server"):
            daemon.run()
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)


@pytest.mark.skipif(
    os.name != "nt", reason="SO_REUSEADDR duplicate-bind is a Windows hazard")
def test_board_server_refuses_duplicate_bind_on_windows() -> None:
    from workflow_app.board import _BoardServer, BoardHandler

    first = _BoardServer(("127.0.0.1", 0), BoardHandler)
    try:
        host, port = first.server_address[:2]
        with pytest.raises(OSError):
            _BoardServer((host, port), BoardHandler)
    finally:
        first.server_close()
