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


def _register_node(engine, config, node_id: str, harness: str, applied: list[str],
                   eval_result: dict[str, Any] | None = None) -> None:
    """Record the init run (init receipt, keyed by node id, harness, version)."""
    verification: dict[str, Any] = {"migrations_applied": applied}
    if eval_result is not None:
        verification["eval"] = eval_result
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
            json.dumps(verification),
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


def cmd_eval(_args: argparse.Namespace) -> int:
    """Run the scenario suite (the pre-live form validation). Exits 0 only
    if every scenario passes."""
    from workflow_app.eval import run_eval

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        result = run_eval(engine)
        print(json.dumps(result, indent=2))
        if result["failed"]:
            print(
                f"eval: FAILED — {result['failed']} of {result['scenarios']} scenarios failed",
                file=sys.stderr,
            )
            return 1
        # The PASS line goes to stderr so stdout stays pure JSON.
        print(
            f"eval: PASS — {result['passed']}/{result['scenarios']} scenarios, "
            f"{result['moves_checked']} moves checked",
            file=sys.stderr,
        )
        return 0
    finally:
        engine.close()


def cmd_selftest(_args: argparse.Namespace) -> int:
    """Run the full selftest (pytest on a scratch DB + MCP contract + eval).
    Exits 0 only if all three pass."""
    from workflow_app.selftest import run_selftest

    result = run_selftest()
    print(json.dumps(result, indent=2, default=str))
    if result["overall"] != "pass":
        print("selftest: FAILED", file=sys.stderr)
        return 1
    # The PASS line goes to stderr so stdout stays pure JSON.
    print("selftest: PASS", file=sys.stderr)
    return 0


def _eval_or_fail(engine, config) -> dict[str, Any] | None:
    """Run the scenario suite and report it. Returns the compact result for
    recording, or None when the eval itself could not run."""
    from workflow_app.eval import run_eval
    from workflow_app.selftest import compact_eval, record_verification

    try:
        result = run_eval(engine)
    except Exception as exc:  # noqa: BLE001 — the eval failing to run is a failure
        print(f"eval: could not run: {exc}", file=sys.stderr)
        return None
    compact = compact_eval(result)
    record_verification(config, "eval", compact)
    if result["failed"]:
        print(
            f"eval: FAILED — {result['failed']} of {result['scenarios']} scenarios failed: "
            + "; ".join(result["failures"]),
            file=sys.stderr,
        )
    else:
        print(
            f"eval: PASS — {result['passed']}/{result['scenarios']} scenarios, "
            f"{result['moves_checked']} moves checked"
        )
    return compact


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
        # The pre-live form validation, before the node is adopted: a
        # failing eval blocks the version transition (the node is not
        # registered, so no live task runs on an unverified version).
        eval_result = _eval_or_fail(engine, config)
        if eval_result is None or eval_result.get("failed"):
            print(
                "init: the scenario suite failed — the node is NOT registered. "
                "Fix the forms/scenarios, or restore from the backup, and re-run init.",
                file=sys.stderr,
            )
            return 1
        node_id = args.node_id or _node_id(config)
        _register_node(engine, config, node_id, args.harness, applied, eval_result)
        if args.project_id:
            _create_project(engine, args.project_id, args.project_name, args.repo)
        print(
            f"init: connected ({health.get('engine')}); migrations applied: {applied or 'none pending'}; "
            f"seeded: {seeded}; node: {node_id}"
        )
    finally:
        engine.close()
    if not args.no_bootstrap:
        from workflow_app.bootstrap import install_bootstrap

        try:
            installed = install_bootstrap(args.harness, config.run_dir)
            print(f"init: bootstrap installed for harness {args.harness!r}: {installed}")
        except ValueError as exc:
            print(f"init: bootstrap skipped: {exc}", file=sys.stderr)
    return 0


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
    """Apply pending migrations, then re-apply the seeds (idempotent), then
    run the scenario suite. A failing eval blocks the version transition:
    migrate exits non-zero and the version is not recorded as verified —
    restore from the mandatory backup instead of running live tasks on it."""
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        applied = apply_migrations(engine, _migrations_dir())
        seeded = apply_seeds(engine, _seeds_dir())
        print(f"migrate: applied: {applied or 'none pending'}; seeded: {seeded}")
        eval_result = _eval_or_fail(engine, config)
        if eval_result is None or eval_result.get("failed"):
            print(
                "migrate: the scenario suite failed — the version is NOT verified. "
                "Restore from the backup (decision #6) and fix the forms/scenarios.",
                file=sys.stderr,
            )
            return 1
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


def cmd_guard_check(args: argparse.Namespace) -> int:
    """Evaluate one tool call against the guard policy (the hook's entry).

    Prints the verdict JSON on stdout; exits 0 (allow) or 2 (deny, the
    reason also on stderr). Fail closed: a missing policy, an unreachable
    DB, or any error denies.
    """
    from workflow_app.guard import guard_check, resolve_role
    from workflow_app.roles import compose_agent_id

    try:
        config = load_config()
        engine = connect(config.db_dsn)
    except Exception as exc:  # noqa: BLE001 — fail closed
        print(json.dumps({"allowed": False, "reason": f"cannot reach the app: {exc}", "rule": None}))
        print(f"guard-check: cannot reach the app: {exc}", file=sys.stderr)
        return 2
    try:
        role, slug = resolve_role(
            engine,
            args.pid,
            args.harness,
            cwd=args.cwd,
            project_root=args.project_root,
        )
        role = args.role or role
        slug = args.slug or slug
        agent_id = compose_agent_id(args.pid, args.harness) if args.pid and args.harness else None
        try:
            verdict = guard_check(
                engine,
                tool=args.tool,
                path=args.path,
                command=args.shell_command,
                cwd=args.cwd,
                project_root=args.project_root,
                role=role,
                slug=slug,
                task_id=slug or None,
                agent_id=agent_id,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed
            print(json.dumps({"allowed": False, "reason": f"guard check failed: {exc}", "rule": None}))
            print(f"guard-check: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(verdict))
        if not verdict.get("allowed"):
            print(f"guard-check: {verdict.get('reason')}", file=sys.stderr)
            return 2
        return 0
    finally:
        engine.close()


def cmd_wake_check(args: argparse.Namespace) -> int:
    """Is a wake needed for this agent? (The wake-gate hook's entry.)

    Prints the verdict JSON on stdout; exits 0 (let the wake through) or
    2 (block the noop wake). If the DB is unreachable, allows the wake
    (the v6 rule-3 analogue: the agent wakes and checks health).
    """
    from workflow_app.guard import resolve_role
    from workflow_app.wake import wake_needed

    try:
        config = load_config()
        engine = connect(config.db_dsn)
    except Exception as exc:  # noqa: BLE001 — allow on outage
        print(json.dumps({"needed": True, "reasons": [f"cannot reach the app: {exc}"]}))
        return 0
    try:
        role, slug = resolve_role(
            engine, args.pid, args.harness, cwd=args.cwd, project_root=args.project_root
        )
        role = args.role or role
        task_id = args.task_id or args.slug or slug or None
        verdict = wake_needed(engine, role, task_id)
        print(json.dumps(verdict))
        return 0 if verdict.get("needed") else 2
    finally:
        engine.close()


def cmd_spawn(args: argparse.Namespace) -> int:
    """Spawn a worker for a task phase (the CLI form of the spawn tool).

    The rules half (plane.spawn) validates and records the spawn notice;
    the harness adapter then spawns the process immediately.
    """
    from workflow_app.adapters import consume_spawn_notices
    from workflow_app.plane import spawn as spawn_tool

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        result = spawn_tool(engine, args.role, args.task_id, args.phase, agent_id=None)
        spawned = consume_spawn_notices(
            engine, config.harness, str(Path(config.run_dir) / "spawns")
        )
        mine = [r for r in spawned if r.get("task_id") == args.task_id and r.get("phase") == args.phase]
        print(json.dumps({"spawn": result, "consumed": mine}))
        return 0 if mine and mine[0].get("spawned") else 1
    finally:
        engine.close()


def cmd_drift_check(args: argparse.Namespace) -> int:
    """Compare the installed bootstrap files against the shipped copies
    (the Layer 6 Q4 drift gate). Exits 0 when clean, 1 when drifted/missing."""
    from workflow_app.bootstrap import drift_check

    config = load_config()
    result = drift_check(args.harness or config.harness, config.run_dir)
    print(json.dumps(result, indent=2))
    return 0 if not result["drifted"] and not result["missing"] else 1


def cmd_backup(args: argparse.Namespace) -> int:
    """Create the mandatory backup (DB snapshot + instruction files).

    Prints the manifest JSON on stdout. Take this after `migrate` and
    before `import-history` (decision #6: backups before migrate are
    mandatory, not advisable).
    """
    from workflow_app.backup import create_backup

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        manifest = create_backup(engine, config, Path(args.out))
        print(json.dumps(manifest, indent=2))
        print(f"backup: written to {args.out}", file=sys.stderr)
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"backup: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.close()


def cmd_import_history(args: argparse.Namespace) -> int:
    """Import a .history/ directory into the DB, once, for one project.

    Refuses without a valid backup (--backup) or when the project was
    already imported (one-time only). Prints the report JSON on stdout.
    Reads the .history/ files; never writes them.
    """
    from workflow_app.history_import import import_history

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        report = import_history(engine, Path(args.history), args.project_id, Path(args.backup))
        print(json.dumps(report, indent=2, default=str))
        print(
            f"import-history: {report['counts']['tasks']} tasks imported, "
            f"{len(report['skipped'])} skipped, {len(report['missing'])} missing artifacts "
            f"(receipt {report['receipt_id']})",
            file=sys.stderr,
        )
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"import-history: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.close()


def cmd_restore(args: argparse.Namespace) -> int:
    """Restore the DB and the instruction files from a backup.

    Refuses without --confirm (it replaces the database). After a
    restore the import receipt is gone, so a re-import is possible.
    """
    from workflow_app.backup import restore_backup

    config = load_config()
    try:
        report = restore_backup(config, Path(args.backup), confirm=args.confirm)
        print(json.dumps(report, indent=2))
        print(f"restore: database restored from {args.backup}", file=sys.stderr)
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"restore: {exc}", file=sys.stderr)
        return 1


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
    init_p.add_argument("--no-bootstrap", action="store_true", help="skip installing the bootstrap files")
    sub.add_parser("seed", help="apply the seed files (idempotent)")
    sub.add_parser("migrate", help="apply pending migrations, then re-apply the seeds, then run the scenario suite")
    sub.add_parser("eval", help="run the scenario suite (the pre-live form validation)")
    sub.add_parser("selftest", help="run the full selftest (pytest on a scratch DB + MCP contract + eval)")
    sub.add_parser("boot", help="start the daemon")
    sub.add_parser("shutdown", help="signal the running daemon to stop")
    gc_p = sub.add_parser("guard-check", help="evaluate one tool call against the guard policy (the hook's entry)")
    gc_p.add_argument("--pid", type=int, default=None, help="agent CLI pid (the hook's parent)")
    gc_p.add_argument("--harness", default=None, help="harness (claude, codex)")
    gc_p.add_argument("--role", default=None, help="role (overrides derivation)")
    gc_p.add_argument("--slug", default=None, help="task slug (overrides derivation)")
    gc_p.add_argument("--tool", required=True, help="tool name (Edit, Write, Read, Bash)")
    gc_p.add_argument("--path", default=None, help="file path (Edit/Write/Read)")
    gc_p.add_argument("--command", dest="shell_command", default=None, help="shell command (Bash)")
    # (dest is shell_command: a --command option would overwrite the
    # subparsers' dest="command", so args.command would be None.)
    gc_p.add_argument("--cwd", default=None, help="session cwd")
    gc_p.add_argument("--project-root", default=None, help="project root")
    wc_p = sub.add_parser("wake-check", help="is a wake needed for this agent? (the wake-gate hook's entry)")
    wc_p.add_argument("--pid", type=int, default=None, help="agent CLI pid (the hook's parent)")
    wc_p.add_argument("--harness", default=None, help="harness (claude, codex)")
    wc_p.add_argument("--role", default=None, help="role (overrides derivation)")
    wc_p.add_argument("--slug", default=None, help="task slug (overrides derivation)")
    wc_p.add_argument("--task-id", default=None, help="task id (overrides derivation)")
    wc_p.add_argument("--cwd", default=None, help="session cwd")
    wc_p.add_argument("--project-root", default=None, help="project root")
    sp_p = sub.add_parser("spawn", help="spawn a worker for a task phase (the CLI form of the spawn tool)")
    sp_p.add_argument("--role", default="worker", help="role to spawn (default: worker)")
    sp_p.add_argument("--task-id", required=True, help="task id")
    sp_p.add_argument("--phase", required=True, help="phase to work")
    dc_p = sub.add_parser("drift-check", help="compare the installed bootstrap files against the shipped copies")
    dc_p.add_argument("--harness", default=None, help="harness (default: the configured one)")
    bk_p = sub.add_parser("backup", help="create the mandatory backup (DB snapshot + instruction files)")
    bk_p.add_argument("--out", required=True, help="backup directory to create")
    ih_p = sub.add_parser("import-history", help="import a .history/ directory into the DB, once, for one project")
    ih_p.add_argument("--history", required=True, help="the .history/ directory to read (never written)")
    ih_p.add_argument("--project-id", required=True, help="project id to import into")
    ih_p.add_argument("--backup", required=True, help="backup directory (must hold a valid manifest)")
    rs_p = sub.add_parser("restore", help="restore the DB and instruction files from a backup")
    rs_p.add_argument("--backup", required=True, help="backup directory to restore from")
    rs_p.add_argument("--confirm", action="store_true", help="required: restore replaces the database")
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
        "eval": cmd_eval,
        "selftest": cmd_selftest,
        "boot": cmd_boot,
        "shutdown": cmd_shutdown,
        "mcp": cmd_mcp,
        "board": cmd_board,
        "guard-check": cmd_guard_check,
        "wake-check": cmd_wake_check,
        "spawn": cmd_spawn,
        "drift-check": cmd_drift_check,
        "backup": cmd_backup,
        "import-history": cmd_import_history,
        "restore": cmd_restore,
        "version": cmd_version,
    }[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
