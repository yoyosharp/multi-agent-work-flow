"""CLI — the terminal entry for lifecycle tools.

Design (§4): CLI forms only for guard_check, boot, shutdown, spawn, init,
update, migrate — the ones hooks, the harness, or the terminal must
invoke. Everything else is an MCP tool. Phase 0 ships install / update /
boot / shutdown; Phase 2 adds mcp (the stdio server the harness spawns
per session); the rest land with their phases. v7.0.1 renames the
app-level `migrate` command to `update`; `migrate` is now the
project-migration command.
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
from workflow_app.db import connect, use_actor
from workflow_app.mcp_server import serve_http, serve_stdio
from workflow_app.update import apply_migrations
from workflow_app.seeds import apply_seeds, verify_agent_role_templates

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"
DEFAULT_SEEDS_DIR = Path(__file__).resolve().parent.parent.parent / "seeds"


def _migrations_dir() -> Path:
    return DEFAULT_MIGRATIONS_DIR


def _seeds_dir() -> Path:
    return DEFAULT_SEEDS_DIR


def _node_id(config) -> str:
    """The node id (not the device MAC). Persisted in the run dir; --node-id overrides.

    Generates when missing — install only. init reads it read-only
    (see _read_node_id): install first, then init, never init before
    install."""
    run_dir = Path(config.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    node_file = run_dir / "node_id"
    if node_file.exists():
        return node_file.read_text(encoding="utf-8").strip()
    node = str(uuid.uuid4())
    node_file.write_text(node, encoding="utf-8")
    return node


def _read_node_id(config) -> str | None:
    """The install-generated node id, read-only. None when install has
    not run on this node yet — init refuses in that case."""
    node_file = Path(config.run_dir) / "node_id"
    if not node_file.is_file():
        return None
    value = node_file.read_text(encoding="utf-8").strip()
    return value or None


def _register_node(engine, config, node_id: str, harness: str, applied: list[str],
                   eval_result: dict[str, Any] | None = None,
                   receipt_type: str = "install") -> None:
    """Record the install / update run (design §2.5).

    Two writes: the nodes row (upsert — install creates it, update
    records the new app_version; is_master / master_version are never
    touched here — the master claim mechanism is out of scope) and the
    init receipt (receipt_type 'install' or 'update'). The DB table
    stays called `init_receipts` — it is a DB artifact, not the command
    name; do not rename it."""
    from workflow_app.db import now_epoch

    verification: dict[str, Any] = {"migrations_applied": applied}
    if eval_result is not None:
        verification["eval"] = eval_result
    engine.execute(
        """INSERT INTO nodes (node_id, created_at, app_version)
           VALUES (%s, %s, %s)
           ON CONFLICT (node_id) DO UPDATE
           SET app_version = EXCLUDED.app_version""",
        (node_id, now_epoch(), config.app_version),
    )
    engine.execute(
        """INSERT INTO init_receipts
           (node_id, harness, workflow_version, receipt_type, platform,
            adaptations, verification, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            node_id,
            harness,
            config.app_version,
            receipt_type,
            f"{platform.system()} {platform.release()}",
            json.dumps({}),
            json.dumps(verification),
            now_epoch(),
        ),
    )


def _seed_project_config(engine, project_id: str) -> None:
    """Seed a project's config rows from the global defaults."""
    from workflow_app.db import now_epoch

    engine.execute(
        """INSERT INTO config (config_key, scope, project_id, config_value, updated_at)
           SELECT config_key, 'project', %s, config_value, %s
           FROM config WHERE scope = 'global'
           ON CONFLICT DO NOTHING""",
        (project_id, now_epoch()),
    )


def _create_project(engine, project_id: str, name: str | None,
                    workflow_version: str | None = None) -> None:
    """Create the project row (global — project_id is unique across all
    nodes) and seed its config from the global defaults. Idempotent
    (ON CONFLICT DO NOTHING) — used by `install` for the fixed sample
    project and by `init` when the project is new on every node. The
    repo location is per (project_id, node_id) and lives in
    project_locations, not here — `init` records it separately."""
    from workflow_app.db import now_epoch

    engine.execute(
        """INSERT INTO projects (project_id, name, workflow_version, created_at)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (project_id, name or project_id, workflow_version, now_epoch()),
    )
    _seed_project_config(engine, project_id)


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


# The sample project `install` creates. Fixed, and NOT the user's real
# project — the real project is added separately afterwards. The id is
# chosen so it cannot collide with a real project (real ids are
# date-prefixed slugs); it has no repo location (project_locations holds
# the repo per node, and the sample has no repository).
SAMPLE_PROJECT_ID = "sample"
SAMPLE_PROJECT_NAME = "Sample project (created by install — not a real project)"


def _parse_env_pairs(pairs: list[str] | None) -> dict[str, str]:
    """Parse --env KEY=VALUE pairs (repeatable). A pair without '=' or
    with an empty key raises ValueError."""
    values: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ValueError(f"--env needs KEY=VALUE, got {pair!r}")
        key, value = pair.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"--env needs KEY=VALUE, got {pair!r}")
        values[key] = value
    return values


def cmd_install(args: argparse.Namespace) -> int:
    """Install the app: write .env, connect, update, seed, register the
    node, create the sample project, run eval as a gate.

    The install command is the setup entry point (user decision
    2026-12-09): it installs the app (mostly DB seeding). It does NOT
    register a real project — that is `init`'s job, alongside install.
    The node harness recorded in the receipt comes from the config
    (WORKFLOW_HARNESS, default "codex"). MCP registration is not part of
    install: it happens from the board Settings page, globally.
    """
    from workflow_app.config import _dotenv_path, write_dotenv_values

    try:
        env_values = _parse_env_pairs(args.env)
        if env_values:
            write_dotenv_values(_dotenv_path(), env_values)
            for key, value in env_values.items():
                os.environ[key] = value
    except ValueError as exc:
        print(f"install: {exc}", file=sys.stderr)
        return 1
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
                "install: the scenario suite failed — the node is NOT registered. "
                "Fix the forms/scenarios, or restore from the backup, and re-run install.",
                file=sys.stderr,
            )
            return 1
        node_id = args.node_id or _node_id(config)
        _register_node(engine, config, node_id, config.harness, applied, eval_result)
        _create_project(engine, SAMPLE_PROJECT_ID, SAMPLE_PROJECT_NAME, None)
        print(
            f"install: connected ({health.get('engine')}); migrations applied: {applied or 'none pending'}; "
            f"seeded: {seeded}; node: {node_id}; sample project: {SAMPLE_PROJECT_ID}"
        )
    finally:
        engine.close()
    return 0


def cmd_seed(_args: argparse.Namespace) -> int:
    """Apply the seed files (idempotent)."""
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        seeded = apply_seeds(engine, _seeds_dir())
        verify_agent_role_templates(engine, _seeds_dir())
        print(f"seed: {seeded}; agent_roles templates in sync")
        return 0
    finally:
        engine.close()


def cmd_update(_args: argparse.Namespace) -> int:
    """Apply pending migrations, then re-apply the seeds (idempotent), then
    run the scenario suite. A failing eval blocks the version transition:
    update exits non-zero and the version is not recorded as verified —
    restore from the mandatory backup instead of running live tasks on it.

    v7.0.1: the app-level `migrate` command is renamed to `update`;
    `migrate` now means project-migration."""
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        applied = apply_migrations(engine, _migrations_dir())
        seeded = apply_seeds(engine, _seeds_dir())
        # Templates are package-owned: seeding syncs them, and any
        # remaining DB/seed hash mismatch fails the update loudly
        # instead of leaving stale instructions live (2027-01-02).
        try:
            verify_agent_role_templates(engine, _seeds_dir())
        except ValueError as exc:
            print(f"update: {exc}", file=sys.stderr)
            return 1
        print(f"update: applied: {applied or 'none pending'}; seeded: {seeded}; "
              "agent_roles templates in sync")
        eval_result = _eval_or_fail(engine, config)
        if eval_result is None or eval_result.get("failed"):
            print(
                "update: the scenario suite failed — the version is NOT verified. "
                "Restore from the backup (decision #6) and fix the forms/scenarios.",
                file=sys.stderr,
            )
            return 1
        # Record the version this node moved to (receipt_type 'update'):
        # compare the node's latest receipt version to app_meta.app_version
        # to check whether the node is up to date. No node_id file means
        # install never ran here — the receipt is skipped (the version is
        # still recorded in app_meta by the migration).
        node_id = _read_node_id(config)
        if node_id is not None:
            _register_node(engine, config, node_id, config.harness, applied,
                           eval_result, receipt_type="update")
        else:
            print(
                "update: no node_id file — install has not run on this node, "
                "so no update receipt was recorded",
                file=sys.stderr,
            )
        return 0
    finally:
        engine.close()


def cmd_init(args: argparse.Namespace) -> int:
    """Register a new project on this node: create the project row globally
    (if new), record this node's repo location, seed its config from the
    global defaults, serve the static resources into the project dir,
    confirm. (v7.0.1: init is the project-registration command, alongside
    install.)

    Install first, then init — never init before install: init reads the
    install-generated node_id (read-only) and refuses when install has
    not run on this node, and refuses when the nodes row does not exist.
    The project is global (project_id unique across all nodes); the repo
    location is per (project_id, node_id), so a project already registered
    globally is fine — init refuses only when the project already exists
    ON THIS NODE.

    Fail-fast: the project id must be given; the repo dir must exist; the
    harness must be claude or codex. Init does NOT run migrations,
    register the node, install the MCP registration, or import history,
    and does NOT depend on the MCP registration (either order works).

    The applied workflow version: a fresh project (no .history/ in the
    repo dir) is post-v7 from birth — the version is set to the app
    version. A project with .history/ is pre-v7 — the version stays NULL
    until `migrate` imports the history and marks it.
    """
    from workflow_app.bootstrap import HARNESSES, install_static_resources, leftover_warning
    from workflow_app.db import now_epoch

    project_id = (args.name or "").strip()
    if not project_id:
        print("init: --name <project-id> is required", file=sys.stderr)
        return 1
    if args.harness not in HARNESSES:
        print(f"init: unknown harness {args.harness!r} (only claude and codex)", file=sys.stderr)
        return 1
    repo = Path(args.location).resolve()
    if not repo.is_dir():
        print(f"init: project directory {str(repo)!r} does not exist", file=sys.stderr)
        return 1
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        health = engine.health()
        if not health.get("ok"):
            print(f"cannot reach the DB: {health.get('error')}", file=sys.stderr)
            return 1
        node_id = _read_node_id(config)
        if node_id is None:
            print(
                "init: no node_id file — install has not run on this node. "
                "Run `workflow-app install` first, then init.",
                file=sys.stderr,
            )
            return 1
        node_row = engine.fetchone(
            "SELECT 1 AS ok FROM nodes WHERE node_id = %s", (node_id,)
        )
        if node_row is None:
            print(
                f"init: node {node_id!r} is not registered in the DB — "
                "run `workflow-app install` first, then init.",
                file=sys.stderr,
            )
            return 1
        location = engine.fetchone(
            """SELECT 1 AS ok FROM project_locations
               WHERE project_id = %s AND node_id = %s""",
            (project_id, node_id),
        )
        if location is not None:
            print(
                f"init: project {project_id!r} is already registered on this "
                f"node — refusing",
                file=sys.stderr,
            )
            return 1
        has_history = (repo / ".history").is_dir()
        workflow_version = None if has_history else config.app_version
        # The project is global: create it if new (a no-op when another
        # node already registered it). The location row is per node.
        _create_project(engine, project_id, project_id, workflow_version)
        engine.execute(
            """INSERT INTO project_locations (project_id, node_id, repo, harness, created_at)
               VALUES (%s, %s, %s, %s, %s)""",
            (project_id, node_id, str(repo), args.harness, now_epoch()),
        )
        installed = install_static_resources(args.harness, str(repo))
        print(
            f"init: project {project_id!r} registered on node {node_id!r} "
            f"(repo: {repo}, harness: {args.harness})"
        )
        if workflow_version:
            print(f"init: workflow version: {workflow_version} (fresh project, post-v7)")
        else:
            print("init: workflow version: pre-v7 (.history/ found — run migrate to import it)")
        for item in installed:
            print(f"init: {item}")
        warning = leftover_warning(repo)
        if warning:
            print(f"init: WARNING: {warning}", file=sys.stderr)
        return 0
    finally:
        engine.close()


def cmd_migrate(args: argparse.Namespace) -> int:
    """Migrate a project (project-migration, v7.0.1). Checks the project's
    applied workflow version first: post-v7 → replace the static files
    via the manifest; pre-v7 → the fail-fast tree (backup, normalized
    data, app stopped), then run the import on the normalized data. The
    current rehearsal process is dropped; this command is the process."""
    from workflow_app.backup import read_manifest
    from workflow_app.bootstrap import leftover_warning, serve_normalization_instruction
    from workflow_app.daemon import is_daemon_running
    from workflow_app.history_import import import_history
    from workflow_app.static_manifest import apply_static_files

    project_id = (args.name or "").strip()
    if not project_id:
        print("migrate: --name <project-id> is required", file=sys.stderr)
        return 1
    config = load_config()
    engine = connect(config.db_dsn)
    try:
        health = engine.health()
        if not health.get("ok"):
            print(f"cannot reach the DB: {health.get('error')}", file=sys.stderr)
            return 1
        # The repo location is per (project_id, node_id) (design §2.5):
        # migrate runs on the repo this node holds. A project with no
        # location row on this node is not registered here — run init first.
        node_id = _read_node_id(config)
        row = engine.fetchone(
            """SELECT p.project_id, p.name, p.workflow_version,
                      pl.repo, pl.harness
               FROM projects p
               LEFT JOIN project_locations pl
                 ON pl.project_id = p.project_id AND pl.node_id = %s
               WHERE p.project_id = %s""",
            (node_id, project_id),
        )
        if row is None:
            print(f"migrate: no such project: {project_id!r} — run init first", file=sys.stderr)
            return 1
        if row.get("repo") is None:
            print(
                f"migrate: project {project_id!r} is not registered on this node "
                "— run init first",
                file=sys.stderr,
            )
            return 1
        repo = row.get("repo") or ""
        harness = row.get("harness") or config.harness
        workflow_version = row.get("workflow_version")
        # Post-v7: replace the static files via the manifest.
        if workflow_version:
            if not repo or not Path(repo).is_dir():
                print(
                    f"migrate: project {project_id!r} has no repo directory on this "
                    f"machine (repo: {repo!r})",
                    file=sys.stderr,
                )
                return 1
            report = apply_static_files(repo, harness)
            engine.execute("UPDATE projects SET workflow_version = %s WHERE project_id = %s", (config.app_version, project_id))
            print(
                f"migrate: project {project_id!r} is post-v7 (version {workflow_version}) — "
                "replaced the static files:"
            )
            warning = leftover_warning(repo)
            if warning:
                print(f"migrate: WARNING: {warning}", file=sys.stderr)
            print(
                f"migrate: added: {report['added'] or 'none'}; "
                f"deleted: {report['deleted'] or 'none'}; "
                f"modified: {report['modified'] or 'none'}; "
                f"renamed: {report['renamed'] or 'none'}; ok: {len(report['ok'])}"
            )
            return 0
        # Pre-v7: the fail-fast tree.
        # 1. A valid backup must exist.
        backup_dir = args.backup
        if not backup_dir:
            print(
                "migrate: no valid backup — run `backup` first, then re-run "
                "migrate with --backup <dir>",
                file=sys.stderr,
            )
            return 1
        try:
            read_manifest(Path(backup_dir))
        except (ValueError, RuntimeError) as exc:
            print(f"migrate: no valid backup: {exc} — run `backup` first", file=sys.stderr)
            return 1
        # 2. The data must be normalized.
        if args.normalized:
            normalized_path = Path(args.normalized)
        else:
            normalized_path = (
                Path(repo).parent / (Path(repo).name + "-normalized") / ".history"
            )
        if not normalized_path.is_dir() or not (normalized_path / "TASK_LIST.md").is_file():
            source_history = str(Path(repo) / ".history")
            instruction = serve_normalization_instruction(
                repo, source_history, str(normalized_path)
            )
            print(
                "migrate: the data is not normalized — normalize it first, using "
                f"the instruction served into the project: {instruction}",
                file=sys.stderr,
            )
            print(
                "migrate: stop the app first, then have an agent (the /helper, "
                "best case) execute the instruction, then re-run migrate",
                file=sys.stderr,
            )
            return 1
        # 3. The app must be stopped (the quiet migration window).
        if is_daemon_running(config):
            print(
                "migrate: the app is running — stop the app first "
                "(`workflow-app shutdown`), then re-run migrate",
                file=sys.stderr,
            )
            return 1
        # All preconditions pass: run the import on the normalized data.
        try:
            report = import_history(engine, normalized_path, project_id, Path(backup_dir))
        except (ValueError, RuntimeError) as exc:
            print(f"migrate: import refused: {exc}", file=sys.stderr)
            return 1
        try:
            engine.execute(
                "UPDATE projects SET workflow_version = %s WHERE project_id = %s",
                (config.app_version, project_id),
            )
        except Exception as exc:  # noqa: BLE001 — the import already committed
            print(
                f"migrate: the import succeeded (receipt {report['receipt_id']}) but "
                f"marking the project post-v7 failed: {exc} — set it by hand: "
                f"UPDATE projects SET workflow_version = '{config.app_version}' "
                f"WHERE project_id = '{project_id}'",
                file=sys.stderr,
            )
            return 1
        warning = leftover_warning(repo)
        if warning:
            print(f"migrate: WARNING: {warning}", file=sys.stderr)
        print(json.dumps(report, indent=2, default=str))
        print(
            f"migrate: {report['counts']['tasks']} tasks imported, "
            f"{len(report['skipped'])} skipped, {len(report['missing'])} missing artifacts "
            f"(receipt {report['receipt_id']}); project {project_id!r} is now post-v7 "
            f"(version {config.app_version})",
            file=sys.stderr,
        )
        return 0
    finally:
        engine.close()


def cmd_boot(_args: argparse.Namespace) -> int:
    """Start the daemon: connect, migrate, run until stopped."""
    from workflow_app.daemon import DaemonBootError, boot_refusal

    config = load_config()
    refusal = boot_refusal(config)
    if refusal:
        print(f"boot: refused — {refusal}", file=sys.stderr)
        return 1
    daemon = Daemon(config)
    applied = daemon.start()
    print(f"boot: daemon pid {os.getpid()}; migrations applied: {applied or 'none pending'}", flush=True)
    print(f"boot: log file {daemon.log_path} (stream it: workflow-app logs --follow)", flush=True)
    try:
        daemon.run()
    except DaemonBootError as exc:
        print(f"boot: failed — {exc}", file=sys.stderr)
        return 1
    finally:
        daemon.stop()
    print("boot: stopped cleanly")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    """Print the daemon log tail; --follow streams it live (kubectl-style)."""
    from workflow_app.daemon_log import daemon_log_path, follow_log, read_log_tail

    path = daemon_log_path(load_config().run_dir)
    if not path.is_file():
        print(
            f"logs: no daemon log at {path} — the daemon has not booted"
            " on this node yet (start it: workflow-app boot)",
            file=sys.stderr,
        )
        return 1
    for line in read_log_tail(path, args.lines):
        print(line)
    if args.follow:
        try:
            follow_log(path, lambda line: print(line, flush=True))
        except KeyboardInterrupt:
            pass
    return 0


def cmd_shutdown(_args: argparse.Namespace) -> int:
    """Signal the running daemon to stop (fire-and-forget)."""
    if shutdown_daemon():
        print("shutdown: signalled the daemon")
        return 0
    print("shutdown: no daemon running")
    return 0


def _print_pause_status(status: dict) -> None:
    state = "PAUSED" if status["paused"] else "not paused"
    print(f"pause: node {status['node_id']} is {state}"
          + (f" (since {status['paused_at']}, by {status['paused_by']})"
             if status["paused"] else ""))
    for agent in status["agents"]:
        print(f"  {agent['state']:<7} {agent['role']:<7} "
              f"{agent['agent_id']}"
              + (f" task {agent['task_id']}" if agent.get("task_id") else ""))
    counts = status["counts"]
    print(f"pause: {counts['working']} working, {counts['held']} held, "
          f"{counts['stale']} stale"
          + (" — clean: safe to update / shut down" if status["clean"]
             else ""))


def cmd_pause(args: argparse.Namespace) -> int:
    """Pause everything on this node cleanly (update / machine shutdown).

    Sets the node pause flag: agents finish the current step, report
    held, and start no new work (claim/transition/spawn refused).
    --wait blocks until every living agent reports held or goes stale.
    --resume clears the flag; agents pick work back up on next wake.
    The flag is in the DB, so it survives a daemon restart.
    """
    from workflow_app.pause import pause_status, set_node_paused, wait_for_held

    config = load_config()
    node_id = _read_node_id(config)
    if not node_id:
        print("pause: no node_id on this node — run `workflow-app install` first",
              file=sys.stderr)
        return 1
    if args.resume and args.wait:
        print("pause: --wait applies to pausing, not to --resume",
              file=sys.stderr)
        return 1
    engine = connect(config.db_dsn)
    try:
        use_actor("human")
        if args.status:
            _print_pause_status(pause_status(engine, node_id))
            return 0
        if args.resume:
            _print_pause_status(set_node_paused(engine, node_id, False, "human"))
            print("pause: resumed — agents pick work back up on next wake")
            return 0
        status = set_node_paused(engine, node_id, True, "human")
        if args.wait and not status["clean"]:
            print(f"pause: waiting up to {args.timeout:g}s for agents to "
                  "report held (or go stale)...")
            status = wait_for_held(engine, node_id,
                                   timeout_seconds=args.timeout,
                                   poll_interval_seconds=args.poll_interval)
        _print_pause_status(status)
        if args.wait and not status["clean"]:
            print("pause: timed out — agents above still working; "
                  "not clean yet", file=sys.stderr)
            return 1
        return 0
    finally:
        engine.close()


def cmd_board(_args: argparse.Namespace) -> int:
    """Serve the board only (standalone, for testing the UI)."""
    from workflow_app.board import serve_board

    print(f"board: serving on 127.0.0.1:{load_config().board_port} (Ctrl-C to stop)")
    serve_board()
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    """Serve the MCP server (stdio by default — the harness spawns it per session)."""
    if args.transport == "stdio":
        serve_stdio(role=getattr(args, "role", None))
    else:
        serve_http()
    return 0


def _load_guard_stdin_payload() -> tuple[str | None, str | None, str | None, str | None]:
    """Read the harness hook JSON from stdin as (tool, path, command, cwd)."""
    if hasattr(sys.stdin, "buffer"):
        raw = sys.stdin.buffer.read().decode("utf-8-sig")
    else:
        raw = sys.stdin.read()
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("hook payload must be a JSON object")
    tool_input = payload.get("tool_input") or {}
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            tool_input = {}
    if not isinstance(tool_input, dict):
        tool_input = {}

    def text(value: object) -> str | None:
        return value if isinstance(value, str) else None

    return (
        text(payload.get("tool_name")),
        text(tool_input.get("file_path")),
        text(tool_input.get("command")),
        text(payload.get("cwd")),
    )


def _guard_project_root(cwd: str) -> str:
    """Walk up from cwd to the enclosing git root, falling back to cwd."""
    probe = Path(cwd).resolve()
    for candidate in (probe, *probe.parents):
        if (candidate / ".git").exists():
            return str(candidate)
    return str(probe)


def cmd_guard_check(args: argparse.Namespace) -> int:
    """Evaluate one tool call against the guard policy (the hook's entry).

    Prints the verdict JSON on stdout; exits 0 (allow) or 2 (deny, the
    reason also on stderr). Fail closed: a missing policy, an unreachable
    DB, or any error denies.
    """
    from workflow_app.guard import guard_check, resolve_role
    from workflow_app.roles import (
        agent_from_cmdline,
        compose_agent_id,
        find_agent_pid,
        proc_cmdline,
    )

    tool = args.tool
    path = args.path
    shell_command = args.shell_command
    cwd = args.cwd
    project_root = args.project_root
    if getattr(args, "stdin", False):
        try:
            hook_tool, hook_path, hook_command, hook_cwd = _load_guard_stdin_payload()
        except Exception as exc:  # noqa: BLE001 — fail closed on bad hook input
            verdict = {"allowed": False, "reason": f"invalid hook input: {exc}", "rule": None}
            print(json.dumps(verdict))
            print(f"guard-check: {verdict['reason']}", file=sys.stderr)
            return 2
        tool = tool or hook_tool
        path = path or hook_path
        if shell_command is None:
            shell_command = hook_command
        cwd = cwd or hook_cwd or os.getcwd()
        if not project_root:
            project_root = _guard_project_root(cwd)

    try:
        config = load_config()
        engine = connect(config.db_dsn)
    except Exception as exc:  # noqa: BLE001 — fail closed
        print(json.dumps({"allowed": False, "reason": f"cannot reach the app: {exc}", "rule": None}))
        print(f"guard-check: cannot reach the app: {exc}", file=sys.stderr)
        return 2
    try:
        pid = args.pid
        harness = args.harness
        start_pid = getattr(args, "start_pid", None)
        if pid is None and start_pid is not None:
            pid = find_agent_pid(start_pid)
        if pid is not None and harness is None:
            harness = agent_from_cmdline(proc_cmdline(pid))
        role, slug = resolve_role(
            engine,
            pid,
            harness,
            cwd=cwd,
            project_root=project_root,
        )
        role = args.role or role
        slug = args.slug or slug
        agent_id = compose_agent_id(pid, harness) if pid and harness else None
        try:
            verdict = guard_check(
                engine,
                tool=tool,
                path=path,
                command=shell_command,
                cwd=cwd,
                project_root=project_root,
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
    from workflow_app.roles import agent_from_cmdline, find_agent_pid, proc_cmdline
    from workflow_app.wake import wake_needed

    try:
        config = load_config()
        engine = connect(config.db_dsn)
    except Exception as exc:  # noqa: BLE001 — allow on outage
        print(json.dumps({"needed": True, "reasons": [f"cannot reach the app: {exc}"]}))
        return 0
    try:
        pid = args.pid
        harness = args.harness
        start_pid = getattr(args, "start_pid", None)
        if pid is None and start_pid is not None:
            pid = find_agent_pid(start_pid)
        if pid is not None and harness is None:
            harness = agent_from_cmdline(proc_cmdline(pid))
        role, slug = resolve_role(
            engine, pid, harness, cwd=args.cwd, project_root=args.project_root
        )
        role = args.role or role
        task_id = args.task_id or args.slug or slug or None
        from workflow_app.roles import compose_agent_id

        agent_id = compose_agent_id(pid, harness) if pid and harness else None
        verdict = wake_needed(engine, role, task_id, agent_id=agent_id)
        print(json.dumps(verdict))
        return 0 if verdict.get("needed") else 2
    finally:
        engine.close()


def cmd_spawn(args: argparse.Namespace) -> int:
    """Spawn a worker for a task phase (the CLI form of the spawn tool).

    The rules half (plane.spawn) validates and records the spawn notice;
    the harness adapter then spawns the process immediately. There is no
    reviewer spawn: review is the plane's review-subagent and
    record_review is plane-called, so --role reviewer is refused by name.
    """
    if getattr(args, "role", "worker") == "reviewer":
        from workflow_app.roles import REVIEWER_ROLE_REFUSAL

        raise ValueError(REVIEWER_ROLE_REFUSAL)
    from workflow_app.adapters import consume_spawn_notices
    from workflow_app.plane import spawn as spawn_tool

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        # CLI spawn is the human path (worker only; reviewer refused above).
        result = spawn_tool(engine, args.role, args.task_id, args.phase,
                            agent_id=None, node_id=_read_node_id(config),
                            human_spawn=True)
        spawned = consume_spawn_notices(
            engine, config.harness, str(Path(config.run_dir) / "spawns"),
            _read_node_id(config),
        )
        mine = [r for r in spawned if r.get("task_id") == args.task_id and r.get("phase") == args.phase]
        print(json.dumps({"spawn": result, "consumed": mine}))
        return 0 if mine and mine[0].get("spawned") else 1
    finally:
        engine.close()


def cmd_drift_check(args: argparse.Namespace) -> int:
    """Compare the installed static files in a project dir against the
    shipped manifest (the Layer 6 Q4 drift gate). Exits 0 when clean, 1
    when drifted/missing. The install is project-scoped, so the check
    takes the project dir (default: the current directory). With
    --repair, apply the manifest and re-merge the hook settings
    (the drift-check repair)."""
    from workflow_app.bootstrap import drift_check, repair_static_files

    config = load_config()
    if args.repair:
        try:
            report = repair_static_files(args.harness or config.harness, args.project_dir)
        except ValueError as exc:
            print(f"drift-check: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2))
        return 0
    try:
        result = drift_check(args.harness or config.harness, args.project_dir)
    except ValueError as exc:
        print(f"drift-check: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0 if not result["drifted"] and not result["missing"] else 1


def cmd_backup(args: argparse.Namespace) -> int:
    """Create the mandatory backup (DB snapshot + instruction files).

    Prints the manifest JSON on stdout. Take this after `update` and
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


def cmd_bind_helper(args: argparse.Namespace) -> int:
    """Bind a live session pid as helper (human action). Helper is
    human-declarable only: agents cannot declare it; the human grants it
    by binding the pid here or on the board. The binding records the
    process start time, so pid reuse does not inherit the grant."""
    from workflow_app.roles import RoleError, bind_helper

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        try:
            row = bind_helper(
                engine, args.pid, args.harness, args.project_id,
                node_id=_read_node_id(config),
            )
        except RoleError as exc:
            print(f"bind-helper: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({
            "bound": row["agent_id"], "pid": row["pid"],
            "harness": row["harness"], "project_id": row["project_id"],
            "bound_by": row["bound_by"],
        }, indent=2))
        return 0
    finally:
        engine.close()


def cmd_unbind_helper(args: argparse.Namespace) -> int:
    """Revoke the helper binding for a pid (human action). The session
    falls back to the plane default."""
    from workflow_app.roles import unbind_helper

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        result = unbind_helper(engine, args.pid, args.harness)
        print(json.dumps(result, indent=2))
        if not result["unbound"]:
            print(f"unbind-helper: no helper binding for pid {args.pid}",
                  file=sys.stderr)
            return 1
        return 0
    finally:
        engine.close()


def cmd_deregister_agent(args):
    from workflow_app.roles import force_deregister
    config=load_config(); engine=connect(config.db_dsn)
    try:
        print(json.dumps(force_deregister(engine,args.agent_id,actor="human"),indent=2)); return 0
    except Exception as exc:
        print(f"deregister-agent: {exc}",file=sys.stderr); return 1
    finally: engine.close()

def cmd_collect_tokens(args: argparse.Namespace) -> int:
    """Collect token usage from harness transcripts into token_usage
    (manual/backfill form of the daemon heartbeat job). Claude
    transcripts only; Codex rows are absent until its format is parsed."""
    from workflow_app.tokens import collect_tokens

    config = load_config()
    engine = connect(config.db_dsn)
    try:
        node_id = _read_node_id(config)
        if node_id is None:
            print("collect-tokens: no node_id file — run install first",
                  file=sys.stderr)
            return 1
        claude_dir = Path(args.claude_dir) if args.claude_dir else None
        report = collect_tokens(engine, node_id, claude_dir=claude_dir)
        print(json.dumps(report, indent=2))
        return 0
    finally:
        engine.close()


def cmd_version(_args: argparse.Namespace) -> int:
    print(f"workflow-app {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="workflow-app", description="v7 workflow application")
    sub = parser.add_subparsers(dest="command", required=True)
    install_p = sub.add_parser("install", help="install the app: write .env, create the schema, seed, register the node, create a sample project")
    install_p.add_argument("--env", action="append", default=None, metavar="KEY=VALUE",
                           help="repeatable: write a key into the .env file and use it for this run "
                                "(a WORKFLOW_* key, or the DB parts db_url / db_username / db_password, "
                                "e.g. --env db_url=localhost:5432/workflow --env db_username=workflow "
                                "--env db_password=secret)")
    install_p.add_argument("--node-id", default=None, help="node id (default: persisted in the run dir)")
    init_p = sub.add_parser("init", help="register a new project: create the project row, seed its config, serve the static resources")
    init_p.add_argument("--name", required=True, help="project id (user-defined, unique)")
    init_p.add_argument("--location", required=True, help="path to the project root directory")
    init_p.add_argument("--harness", required=True, choices=["claude", "codex"],
                        help="which harness the project uses")
    sub.add_parser("seed", help="apply the seed files (idempotent)")
    sub.add_parser("update", help="apply pending migrations, then re-apply the seeds, then run the scenario suite")
    mg_p = sub.add_parser("migrate", help="migrate a project: post-v7 replaces the static files; pre-v7 imports the normalized history (fail-fast on missing backup / unnormalized data / running app)")
    mg_p.add_argument("--name", required=True, help="project id to migrate")
    mg_p.add_argument("--backup", default=None, help="backup directory (must hold a valid manifest)")
    mg_p.add_argument("--normalized", default=None, help="normalized .history/ directory to import (default: <repo>-normalized/.history)")
    sub.add_parser("eval", help="run the scenario suite (the pre-live form validation)")
    sub.add_parser("selftest", help="run the full selftest (pytest on a scratch DB + MCP contract + eval)")
    sub.add_parser("boot", help="start the daemon")
    logs_p = sub.add_parser("logs", help="print the daemon log tail (--follow streams it live)")
    logs_p.add_argument("--follow", action="store_true",
                        help="stream new log lines as they are written (Ctrl-C to stop)")
    logs_p.add_argument("--lines", type=int, default=100,
                        help="tail lines to print first (default: 100)")
    sub.add_parser("shutdown", help="signal the running daemon to stop")
    pause_p = sub.add_parser("pause", help="pause everything on this node cleanly (prepare for update / machine shutdown); --resume releases it")
    pause_p.add_argument("--resume", action="store_true",
                         help="clear the pause; agents resume on next wake")
    pause_p.add_argument("--wait", action="store_true",
                         help="block until every living agent reports held or goes stale")
    pause_p.add_argument("--timeout", type=float, default=300,
                         help="--wait timeout in seconds (default 300)")
    pause_p.add_argument("--poll-interval", type=float, default=5,
                         help="--wait poll interval in seconds (default 5)")
    pause_p.add_argument("--status", action="store_true",
                         help="print the pause state and per-agent working/held/stale, change nothing")
    gc_p = sub.add_parser("guard-check", help="evaluate one tool call against the guard policy (the hook's entry)")
    gc_p.add_argument("--pid", type=int, default=None, help="agent CLI pid (the hook's parent)")
    gc_p.add_argument("--start-pid", type=int, default=None,
                      help="walk up from this pid to find the agent CLI (Windows hooks)")
    gc_p.add_argument("--stdin", action="store_true",
                      help="read tool, path, command, and cwd from hook payload JSON on stdin (Windows hooks)")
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
    wc_p.add_argument("--start-pid", type=int, default=None,
                      help="walk up from this pid to find the agent CLI (Windows hooks)")
    wc_p.add_argument("--harness", default=None, help="harness (claude, codex)")
    wc_p.add_argument("--role", default=None, help="role (overrides derivation)")
    wc_p.add_argument("--slug", default=None, help="task slug (overrides derivation)")
    wc_p.add_argument("--task-id", default=None, help="task id (overrides derivation)")
    wc_p.add_argument("--cwd", default=None, help="session cwd")
    wc_p.add_argument("--project-root", default=None, help="project root")
    sp_p = sub.add_parser("spawn", help="spawn a worker for a task phase (human path; --role reviewer is refused — review is the plane's review-subagent, record_review is plane-called)")
    sp_p.add_argument("--role", default="worker", choices=["worker", "reviewer"], help="role to spawn (default: worker; reviewer is refused by name)")
    sp_p.add_argument("--task-id", required=True, help="task id")
    sp_p.add_argument("--phase", required=True, help="phase to work")
    dc_p = sub.add_parser("drift-check", help="compare the installed static files in a project dir against the shipped manifest")
    dc_p.add_argument("--harness", default=None, help="harness (default: the configured one)")
    dc_p.add_argument("--project-dir", default=".", help="project directory to check (default: the current directory)")
    dc_p.add_argument("--repair", action="store_true", help="repair: apply the manifest and re-merge the hook settings")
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
    mcp_p.add_argument("--role", choices=["plane", "worker", "helper", "scoper"],
                       default=None,
                       help="stdio only: expose only this role's tools "
                            "(context-tax trim; default: all tools)")
    bh_p = sub.add_parser("bind-helper", help="bind a live session pid as helper (human only — agents cannot declare helper)")
    bh_p.add_argument("--pid", type=int, required=True, help="the agent session pid to bind")
    bh_p.add_argument("--harness", required=True, choices=["claude", "codex"],
                      help="which harness the session runs")
    bh_p.add_argument("--project-id", required=True, help="project the helper works on")
    dg_p = sub.add_parser("deregister-agent", help="force-remove dead agent from registry (human only)")
    dg_p.add_argument("--agent-id", required=True)
    dg_p.add_argument("--force", action="store_true", required=True)
    uh_p = sub.add_parser("unbind-helper", help="revoke the helper binding for a pid (human only)")
    uh_p.add_argument("--pid", type=int, required=True, help="the bound session pid")
    uh_p.add_argument("--harness", default=None, choices=["claude", "codex"],
                      help="harness (default: any)")
    sub.add_parser("board", help="serve the board only (standalone, for testing the UI)")
    ct_p = sub.add_parser("collect-tokens", help="collect token usage from harness transcripts (Claude) into token_usage")
    ct_p.add_argument("--claude-dir", default=None, help="Claude transcript root (default ~/.claude/projects)")
    sub.add_parser("version", help="print the version")
    return parser


def main(argv: list[str] | None = None) -> int:
    use_actor("system")
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = {
        "install": cmd_install,
        "init": cmd_init,
        "seed": cmd_seed,
        "update": cmd_update,
        "migrate": cmd_migrate,
        "eval": cmd_eval,
        "selftest": cmd_selftest,
        "boot": cmd_boot,
        "logs": cmd_logs,
        "shutdown": cmd_shutdown,
        "pause": cmd_pause,
        "mcp": cmd_mcp,
        "board": cmd_board,
        "guard-check": cmd_guard_check,
        "wake-check": cmd_wake_check,
        "spawn": cmd_spawn,
        "drift-check": cmd_drift_check,
        "backup": cmd_backup,
        "import-history": cmd_import_history,
        "restore": cmd_restore,
        "bind-helper": cmd_bind_helper,
        "unbind-helper": cmd_unbind_helper,
        "deregister-agent": cmd_deregister_agent,
        "collect-tokens": cmd_collect_tokens,
        "version": cmd_version,
    }[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
