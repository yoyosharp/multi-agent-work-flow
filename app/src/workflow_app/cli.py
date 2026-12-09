"""CLI — the terminal entry for lifecycle tools.

Design (§4): CLI forms only for guard_check, boot, shutdown, spawn, init,
migrate — the ones hooks, the harness, or the terminal must invoke. Everything
else is an MCP tool. Phase 0 ships init / migrate / boot / shutdown; Phase 2
adds mcp (the stdio server the harness spawns per session); the rest land
with their phases.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import uuid
from pathlib import Path

from workflow_app import __version__
from workflow_app.config import load_config
from workflow_app.daemon import Daemon, shutdown_daemon
from workflow_app.db import connect
from workflow_app.mcp_server import serve_http, serve_stdio
from workflow_app.migrate import apply_migrations
from workflow_app.seeds import apply_seeds

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"
DEFAULT_SEEDS_DIR = Path(__file__).resolve().parent.parent.parent / "seeds"


def _migrations_dir() -> Path:
    return DEFAULT_MIGRATIONS_DIR


def _seeds_dir() -> Path:
    return DEFAULT_SEEDS_DIR


def _node_id(config) -> str:
    """The node id (not the device MAC). Persisted in the run dir; --node-id overrides."""
    run_dir = Path(config.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    node_file = run_dir / "node_id"
    if node_file.exists():
        return node_file.read_text(encoding="utf-8").strip()
    node = str(uuid.uuid4())
    node_file.write_text(node, encoding="utf-8")
    return node


def _register_node(engine, config, node_id: str, harness: str, applied: list[str]) -> None:
    """Record the init run (init receipt, keyed by node id, harness, version)."""
    engine.execute(
        """INSERT INTO init_receipts
           (node_id, harness, version, platform, adaptations, verification)
           VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)""",
        (
            node_id,
            harness,
            config.app_version,
            f"{platform.system()} {platform.release()}",
            json.dumps({}),
            json.dumps({"migrations_applied": applied}),
        ),
    )


def _create_project(engine, project_id: str, name: str | None, repo: str | None) -> None:
    """Create the project row and seed its config from the global defaults."""
    engine.execute(
        """INSERT INTO projects (project_id, name, repo)
           VALUES (%s, %s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (project_id, name or project_id, repo),
    )
    engine.execute(
        """INSERT INTO config (config_key, scope, project_id, config_value)
           SELECT config_key, 'project', %s, config_value
           FROM config WHERE scope = 'global'
           ON CONFLICT DO NOTHING""",
        (project_id,),
    )


def cmd_init(args: argparse.Namespace) -> int:
    """Connect, create the schema, run migrations, register the node, seed, add the project."""
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        health = engine.health()
        if not health.get("ok"):
            print(f"cannot reach the DB: {health.get('error')}", file=sys.stderr)
            return 1
        applied = apply_migrations(engine, _migrations_dir())
        seeded = apply_seeds(engine, _seeds_dir())
        node_id = args.node_id or _node_id(config)
        _register_node(engine, config, node_id, args.harness, applied)
        if args.project_id:
            _create_project(engine, args.project_id, args.project_name, args.repo)
        print(
            f"init: connected ({health.get('engine')}); migrations applied: {applied or 'none pending'}; "
            f"seeded: {seeded}; node: {node_id}"
        )
        return 0
    finally:
        engine.close()


def cmd_seed(_args: argparse.Namespace) -> int:
    """Apply the seed files (idempotent)."""
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        seeded = apply_seeds(engine, _seeds_dir())
        print(f"seed: {seeded}")
        return 0
    finally:
        engine.close()


def cmd_migrate(_args: argparse.Namespace) -> int:
    """Apply pending migrations, then re-apply the seeds (idempotent)."""
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        applied = apply_migrations(engine, _migrations_dir())
        seeded = apply_seeds(engine, _seeds_dir())
        print(f"migrate: applied: {applied or 'none pending'}; seeded: {seeded}")
        return 0
    finally:
        engine.close()


def cmd_boot(_args: argparse.Namespace) -> int:
    """Start the daemon: connect, migrate, run until stopped."""
    daemon = Daemon()
    applied = daemon.start()
    print(f"boot: daemon pid {os.getpid()}; migrations applied: {applied or 'none pending'}")
    try:
        daemon.run()
    finally:
        daemon.stop()
    print("boot: stopped cleanly")
    return 0


def cmd_shutdown(_args: argparse.Namespace) -> int:
    """Signal the running daemon to stop (fire-and-forget)."""
    if shutdown_daemon():
        print("shutdown: signalled the daemon")
        return 0
    print("shutdown: no daemon running")
    return 0


def cmd_board(_args: argparse.Namespace) -> int:
    """Serve the board only (standalone, for testing the UI)."""
    from workflow_app.board import serve_board

    print(f"board: serving on 127.0.0.1:{load_config().board_port} (Ctrl-C to stop)")
    serve_board()
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    """Serve the MCP server (stdio by default — the harness spawns it per session)."""
    if args.transport == "stdio":
        serve_stdio()
    else:
        serve_http()
    return 0


def cmd_version(_args: argparse.Namespace) -> int:
    print(f"workflow-app {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="workflow-app", description="v7 workflow application")
    sub = parser.add_subparsers(dest="command", required=True)
    init_p = sub.add_parser("init", help="connect, create the schema, register the node, seed, add the project")
    init_p.add_argument("--project-id", default=None, help="project id to register (e.g. national-asset-income-db)")
    init_p.add_argument("--project-name", default=None, help="project display name")
    init_p.add_argument("--repo", default=None, help="project repository path / URL")
    init_p.add_argument("--node-id", default=None, help="node id (default: persisted in the run dir)")
    init_p.add_argument("--harness", default="unknown", help="harness this node runs (claude, codex, ...)")
    sub.add_parser("seed", help="apply the seed files (idempotent)")
    sub.add_parser("migrate", help="apply pending migrations, then re-apply the seeds")
    sub.add_parser("boot", help="start the daemon")
    sub.add_parser("shutdown", help="signal the running daemon to stop")
    mcp_p = sub.add_parser("mcp", help="serve the MCP server (stdio, or streamable-http)")
    mcp_p.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    sub.add_parser("board", help="serve the board only (standalone, for testing the UI)")
    sub.add_parser("version", help="print the version")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = {
        "init": cmd_init,
        "seed": cmd_seed,
        "migrate": cmd_migrate,
        "boot": cmd_boot,
        "shutdown": cmd_shutdown,
        "mcp": cmd_mcp,
        "board": cmd_board,
        "version": cmd_version,
    }[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
