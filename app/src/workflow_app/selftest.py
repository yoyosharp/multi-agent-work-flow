"""Selftest — Layer 4 Q4 (selftest scope, decided at build time).

The v7 equivalent of v6's selftest + eval. Scope, decided here inside the
decided contract (selftest is the proof-it-fails discipline; a failing
suite blocks the version transition — draft Layer 4 brief):

- pytest: the full test suite (all phases), run on a SCRATCH database
  (``workflow_selftest``), never on the live DB — the suite includes the
  migration-chain test, which drops and re-creates the schema, so running
  it against a live DB would destroy live state.
- MCP contract: the tool list equals the decided list (37 tools, each with
  an inputSchema), and the role-instruction + assembled-instruction
  resources serve for every role (and for a task).
- eval: the scenario suite (the pre-live form validation).

``workflow-app selftest`` runs all three and exits 0 only if all pass.
Results are recorded in the latest init receipt's ``verification`` jsonb
(best effort — the DBML's designated place for selftest/eval results).

``update`` (and ``install``) run only the eval after seeding — the pre-live
form validation the design requires at update time. The full selftest is
a separate operator command; making every update create a scratch DB and
run the whole suite would make migration slow and fragile. A failing eval
at update time blocks the version transition: update exits non-zero and
does not record the version as verified — the operator restores from the
mandatory backup (decision #6) instead of running live tasks on it.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from workflow_app.config import Config, load_config
from workflow_app.db import connect, now_epoch, parse_json, use_actor
from workflow_app.update import apply_migrations
from workflow_app.seeds import agent_role_template_drift, apply_seeds

# The decided MCP tool list (design §3, 31 tools; v7.0.5 adds
# resolve_slot for the decisiveness protocol, node_pause for the
# clean node wind-down, ack_notice for the notice/wake-gate fix, release_claim for claim release/re-token — 36 tools; get_artifact for evidence reads — 37 tools). The contract check
# asserts the server serves exactly this set — a missing or extra tool is
# a contract break, not a silent drift.
EXPECTED_TOOLS = [
    "ack_decision",
    "ack_notice",
    "ask_qa",
    "claim",
    "closecheck",
    "create_task",
    "declare_role",
    "fill_decision",
    "get_artifact",
    "get_form",
    "get_inbox",
    "get_notices",
    "get_task",
    "health_check",
    "heartbeat",
    "list_forms",
    "list_tasks",
    "liveness",
    "load_config",
    "log_work",
    "metrics",
    "node_pause",
    "pending_area",
    "prepare_delivery",
    "ratify",
    "record_review",
    "register_agent",
    "release_claim",
    "release_decision",
    "request_review",
    "resolve_slot",
    "send_inbox",
    "spawn",
    "status",
    "submit_artifact",
    "transition",
    "update_task",
]

SCRATCH_DB = "workflow_selftest"

# Role-template size budget (C12): warn, never refuse — like the
# artifact budget. Chars are measured on seeds/agent_roles.json (the
# fresh-install text; migration 0036 carries the same transforms to
# existing DBs; 0038 directive/blocked-surface paragraphs raised
# plane/worker/reviewer). Budgets sit just above current sizes
# so growth is visible in the selftest summary before it is paid on
# every boot + compaction reload.
TEMPLATE_BUDGET_CHARS = {
    # 12-25: plane raised 11900 -> 12200 for the no-interactive-prompt
    # rule (human ruling: selection prompts block the flow); later 12-25
    # raised again 12200 -> 13600 for the close-adjudication
    # and final-review-delta procedures; worker 8800 -> 9400 for the
    # per-instruction evidence contract.
    "plane": 13600,
    "worker": 9400,
        "helper": 1700,
    "scoper": 2100,
}


STATIC_BUDGET_CHARS = 5000
def static_budget_report(app_dir=None):
    app_dir = app_dir or Path(__file__).resolve().parent.parent.parent
    files={}
    for p in sorted(list((app_dir/"bootstrap/commands").glob("*.md"))+list((app_dir/"bootstrap/codex/skills").glob("*/SKILL.md"))):
        chars=len(p.read_text(encoding="utf-8")); files[str(p.relative_to(app_dir))]={"chars":chars,"budget":STATIC_BUDGET_CHARS,"over":chars>STATIC_BUDGET_CHARS}
    return {"files":files,"warnings":[f"static {k} {v['chars']} over {STATIC_BUDGET_CHARS} (warn only)" for k,v in files.items() if v["over"]]}

def template_budget_report(app_dir: Path | None = None) -> dict[str, Any]:
    """Per-role template chars vs budget, with warnings for overruns."""
    app_dir = app_dir or Path(__file__).resolve().parent.parent.parent
    data = json.loads(
        (app_dir / "seeds" / "agent_roles.json").read_text(encoding="utf-8"))
    roles: dict[str, Any] = {}
    warnings: list[str] = []
    for role in data["agent_roles"]:
        chars = len(role["template"])
        budget = TEMPLATE_BUDGET_CHARS.get(role["name"])
        over = budget is not None and chars > budget
        roles[role["name"]] = {"chars": chars, "budget": budget, "over": over}
        if over:
            warnings.append(
                f"template {role['name']!r} is {chars} chars, over its "
                f"{budget}-char budget (warn only — slim or raise the budget)")
    return {"roles": roles, "warnings": warnings}


def _replace_db(dsn: str, db_name: str) -> str:
    """The DSN with its database replaced, query preserved (a socket
    DSN carries ?host=<dir> — rsplit("/") would eat it)."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(dsn)
    if parts.scheme:
        return urlunsplit(parts._replace(path="/" + db_name))
    if "/" in dsn:
        return dsn.rsplit("/", 1)[0] + "/" + db_name
    return dsn + "/" + db_name


def _scratch_dsn(config: Config) -> str:
    """The DSN with the database replaced by the scratch DB."""
    return _replace_db(config.db_dsn, SCRATCH_DB)


# Scratch DB names are module constants; they are still validated before
# being interpolated into DDL (identifiers cannot be query parameters).
_SCRATCH_DB_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _maintenance_dsn(dsn: str) -> str:
    """The DSN with the database replaced by `postgres` (the maintenance
    database that always exists). The scratch-DB helpers connect here,
    never to the DSN's own database — so the caller's DSN may point at
    the scratch DB itself (as the tests' monkeypatched DSN does) without
    the helper trying to drop the database it is connected to."""
    return _replace_db(dsn, "postgres")


def create_scratch_db(admin_dsn: str, db_name: str, template: str | None = None) -> None:
    """Create a fresh scratch database named ``db_name``, as the DSN user.

    No privilege escalation: connects to the `postgres` maintenance
    database on the same server and runs ``DROP DATABASE IF EXISTS`` /
    ``CREATE DATABASE`` as SQL. The connection is autocommit (the Engine
    port connects with autocommit), which CREATE DATABASE needs — it
    cannot run inside a transaction block. The created DB is owned by
    the DSN user.

    Requires the DSN user to have CREATEDB — a one-time setup, run as the
    postgres superuser: ``ALTER USER workflow CREATEDB;``. That is a
    slight privilege increase on the app user, the standard trade-off
    for a dev/test setup (the selftest needs to create and drop its
    scratch DBs). (v7.0.2: this replaces the old ``dropdb``/``createdb``
    calls run as the postgres superuser, which failed on machines
    without passwordless access to that user.)
    """
    if not _SCRATCH_DB_NAME_RE.match(db_name):
        raise ValueError(f"refusing to create scratch database with unsafe name: {db_name!r}")
    if template is not None and not _SCRATCH_DB_NAME_RE.match(template):
        raise ValueError(f"refusing unsafe template database name: {template!r}")
    engine = connect(_maintenance_dsn(admin_dsn))
    try:
        try:
            engine.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        except Exception as exc:
            raise RuntimeError(
                f"cannot drop the scratch database {db_name!r} as the DSN user: {exc}"
            ) from exc
        try:
            suffix = f' TEMPLATE "{template}"' if template else ""
            engine.execute(f'CREATE DATABASE "{db_name}"{suffix}')
        except Exception as exc:
            raise RuntimeError(
                f"cannot create the scratch database {db_name!r} as the DSN user — "
                "the DSN user needs CREATEDB (one-time, as the postgres "
                "superuser: ALTER USER workflow CREATEDB;): "
                f"{exc}"
            ) from exc
    finally:
        engine.close()


def drop_scratch_db(admin_dsn: str, db_name: str) -> None:
    """Drop the scratch database named ``db_name`` if it exists (same
    connection rules as :func:`create_scratch_db`). Never fails on a
    missing DB; other errors propagate."""
    if not _SCRATCH_DB_NAME_RE.match(db_name):
        raise ValueError(f"refusing to drop scratch database with unsafe name: {db_name!r}")
    engine = connect(_maintenance_dsn(admin_dsn))
    try:
        engine.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
    finally:
        engine.close()


def ensure_template_db(admin_dsn: str, app_dir: Path) -> str:
    """Migrated+seeded template DB for fast scratch clones (test fixtures).

    Named by a hash of migrations+seeds, so a stale template from older
    code is never reused; built once, then each scratch DB is a
    CREATE DATABASE ... TEMPLATE clone instead of replaying every
    migration + seed per test. Returns the template name."""
    import hashlib

    h = hashlib.sha1()
    for base in (app_dir / "migrations", app_dir / "seeds"):
        for f in sorted(base.rglob("*")):
            if f.is_file():
                h.update(str(f.relative_to(app_dir)).encode())
                h.update(f.read_bytes())
    name = f"workflow_tpl_{h.hexdigest()[:12]}"
    engine = connect(_maintenance_dsn(admin_dsn))
    try:
        row = engine.fetchone(
            "SELECT 1 AS ok FROM pg_database WHERE datname = %s", (name,))
    finally:
        engine.close()
    if row:
        return name
    create_scratch_db(admin_dsn, name)
    engine = connect(_replace_db(admin_dsn, name))
    try:
        apply_migrations(engine, app_dir / "migrations")
        apply_seeds(engine, app_dir / "seeds")
    finally:
        engine.close()
    return name


def _create_scratch_db(config: Config) -> None:
    """Create the selftest scratch DB (owned by the workflow role)."""
    create_scratch_db(config.db_dsn, SCRATCH_DB)


def _drop_scratch_db(config: Config) -> None:
    """Drop the selftest scratch DB if it exists."""
    drop_scratch_db(config.db_dsn, SCRATCH_DB)


def _parse_pytest_tail(output: str) -> dict[str, Any]:
    passed = re.search(r"(\d+) passed", output)
    failed = re.search(r"(\d+) failed", output)
    skipped = re.search(r"(\d+) skipped", output)
    # Full failure list: the last-5-lines tail hid failures beyond it
    # (2026-12-28 fix8 report: a 5th failure invisible in the tail).
    failures = [line.strip() for line in output.splitlines()
                if line.startswith("FAILED ")]
    errors = [line.strip() for line in output.splitlines()
              if line.startswith("ERROR ")]
    return {
        "passed": int(passed.group(1)) if passed else 0,
        "failed": int(failed.group(1)) if failed else 0,
        "skipped": int(skipped.group(1)) if skipped else 0,
        "failures": failures,
        "errors": errors,
        "tail": output.strip().splitlines()[-5:] if output.strip() else [],
    }


def _selftest_env(scratch_dsn: str) -> dict[str, str]:
    """Subprocess env for the suite: no live .env / shell workflow
    config leaks in. Every WORKFLOW_* key is dropped (harness, ports,
    run dir, spawn settings — a live WORKFLOW_HARNESS=claude made
    test_adoption fail on a healthy package), the db parts are dropped,
    then only the scratch DSN + absent dotenv are set."""
    import os

    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("WORKFLOW_")
           and k.lower() not in {"db_url", "db_username", "db_password"}}
    env["WORKFLOW_DOTENV_PATH"] = "/nonexistent/workflow-selftest.env"
    env["WORKFLOW_DB_DSN"] = scratch_dsn
    return env


def _run_pytest(app_dir: Path, scratch_dsn: str) -> dict[str, Any]:
    """The full pytest suite, on the scratch DB, in a subprocess.

    Env isolation (v7.0.4 fix): the db_url / db_username / db_password
    parts are the primary DSN form and would override the scratch
    WORKFLOW_DB_DSN, and a real .env in the app folder would re-supply
    them — so the parts are popped from the subprocess env and
    WORKFLOW_DOTENV_PATH points at an absent file. Without this, the
    suite's destructive schema fixtures run against the real DB on any
    machine with a real .env."""
    env = _selftest_env(scratch_dsn)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(app_dir / "tests"), "-q"],
        cwd=str(app_dir), env=env, capture_output=True, text=True, timeout=600,
    )
    result = _parse_pytest_tail(proc.stdout + proc.stderr)
    result["returncode"] = proc.returncode
    result["ok"] = proc.returncode == 0
    return result


async def _mcp_contract_async(config: Config) -> dict[str, Any]:
    """The MCP contract: the decided tool list, each with an inputSchema,
    and the role-instruction + assembled-instruction resources serving."""
    from mcp.client import Client

    from workflow_app.mcp_server import (
        TOOL_EXAMPLES,
        build_server,
        validate_tool_example,
    )
    from workflow_app.plane import create_task
    from workflow_app.roles import declare_role

    failures: list[str] = []
    server = build_server(config)
    async with Client(server) as client:
        tools = await client.list_tools()
        names = sorted(t.name for t in tools.tools)
        if names != EXPECTED_TOOLS:
            failures.append(
                f"tool list mismatch: missing {sorted(set(EXPECTED_TOOLS) - set(names))}, "
                f"extra {sorted(set(names) - set(EXPECTED_TOOLS))}"
            )
        for tool in tools.tools:
            schema = getattr(tool, "input_schema", None)
            if not isinstance(schema, dict) or schema.get("type") != "object":
                failures.append(f"tool {tool.name!r} has no object input_schema")
                continue
            # TOOL_EXAMPLES schema validation (C10): every example must
            # parse and validate against the tool's real input schema.
            example = TOOL_EXAMPLES.get(tool.name)
            if example is None:
                failures.append(f"tool {tool.name!r} has no TOOL_EXAMPLES entry")
            else:
                failures.extend(
                    validate_tool_example(tool.name, example, schema))
        # Unknown-parameter refusal probe (C9): a guessed parameter is
        # refused by name, never silently ignored.
        probe = await client.call_tool(
            "health_check", {"selftest_unknown_param": 1})
        probe_text = probe.content[0].text if probe.content else ""
        if not probe.is_error or "selftest_unknown_param" not in probe_text:
            failures.append(
                "unknown-parameter probe: health_check accepted "
                f"selftest_unknown_param ({probe_text!r})")
        for role in ("plane", "worker", "helper", "scoper"):
            res = await client.read_resource(f"workflow://instructions/{role}")
            text = res.contents[0].text if res.contents else ""
            if not text.strip():
                failures.append(f"resource workflow://instructions/{role} is empty")
            asm = await client.read_resource(f"workflow://assembled/{role}")
            text = asm.contents[0].text if asm.contents else ""
            if not text.strip():
                failures.append(f"resource workflow://assembled/{role} is empty")
        # The task-scoped assembled resource, for a real task.
        from workflow_app.db import connect as _connect
        from workflow_app.eval import _cleanup_task

        engine = _connect(config.db_dsn)
        task_id = "selftest-contract-task"
        try:
            engine.execute(
                "INSERT INTO projects (project_id, name, created_at) VALUES ('selftest', 'selftest', %s) "
                "ON CONFLICT (project_id) DO NOTHING",
                (now_epoch(),),
            )
            # The plane claims the selftest project (design §2.5, item 4):
            # the project row must exist before the claim.
            plane = declare_role(engine, "plane", pid=999993, harness="selftest",
                                 project_id="selftest")
            create_task(engine, "bugfix", "selftest contract check", "selftest",
                        task_id=task_id, agent_id=plane["agent_id"])
            asm = await client.read_resource(f"workflow://assembled/worker/{task_id}")
            text = asm.contents[0].text if asm.contents else ""
            if not text.strip() or task_id not in text:
                failures.append(
                    "resource workflow://assembled/worker/<task_id> did not "
                    "carry the task"
                )
        finally:
            _cleanup_task(engine, task_id)
            engine.close()
    return {
        "tools": len(names),
        "resources_checked": 10,
        "failures": failures,
    }


def _mcp_contract(config: Config) -> dict[str, Any]:
    return asyncio.run(_mcp_contract_async(config))


def compact_eval(result: dict[str, Any]) -> dict[str, Any]:
    """The eval summary without the per-scenario detail (for recording in
    an init receipt's verification jsonb)."""
    return {
        "scenarios": result.get("scenarios"),
        "passed": result.get("passed"),
        "failed": result.get("failed"),
        "moves_checked": result.get("moves_checked"),
        "failures": result.get("failures"),
    }


def _node_id(config: Config) -> str | None:
    node_file = Path(config.run_dir) / "node_id"
    if node_file.exists():
        return node_file.read_text(encoding="utf-8").strip()
    return None


def record_verification(config: Config, kind: str, result: dict[str, Any]) -> bool:
    """Record a selftest/eval result in the latest init receipt's
    verification jsonb (the DBML's designated place). Best effort: returns
    False when there is no receipt to update (e.g. selftest ran before any
    install) instead of failing the caller."""
    node_id = _node_id(config)
    if node_id is None:
        return False
    try:
        engine = connect(config.db_dsn)
        try:
            row = engine.fetchone(
                "SELECT receipt_id, verification FROM init_receipts WHERE node_id = %s "
                "ORDER BY receipt_id DESC LIMIT 1",
                (node_id,),
            )
            if row is None:
                return False
            # verification is stored as TEXT JSON (design §3.1): merge in
            # Python and write the whole value back.
            verification = parse_json(row.get("verification")) or {}
            verification[kind] = result
            engine.execute(
                "UPDATE init_receipts SET verification = %s WHERE receipt_id = %s",
                (json.dumps(verification), row["receipt_id"]),
            )
            return True
        finally:
            engine.close()
    except Exception:
        return False


def run_selftest(config: Config | None = None, app_dir: Path | None = None) -> dict[str, Any]:
    """Run the full selftest on a scratch DB. Returns the summary."""
    use_actor("system")
    from workflow_app.eval import run_eval

    config = config or load_config()
    app_dir = app_dir or Path(__file__).resolve().parent.parent.parent
    scratch_dsn = _scratch_dsn(config)
    summary: dict[str, Any] = {"pytest": None, "mcp_contract": None, "eval": None}
    # Template budget: warn in the summary, never block (C12).
    summary["template_budget"] = template_budget_report(app_dir)
    try:
        _create_scratch_db(config)
        engine = connect(scratch_dsn)
        try:
            apply_migrations(engine, app_dir / "migrations")
            apply_seeds(engine, app_dir / "seeds")
            # DB template hash vs seed hash: the text agents boot with
            # must be the shipped text (2027-01-02 stale-template defect;
            # budget report alone measures only the seed file).
            drift = agent_role_template_drift(engine, app_dir / "seeds")
            summary["template_sync"] = {
                "ok": not drift, "drift": drift}
            summary["pytest"] = _run_pytest(app_dir, scratch_dsn)
            summary["mcp_contract"] = _mcp_contract(Config(db_dsn=scratch_dsn))
            summary["eval"] = run_eval(engine)
        finally:
            engine.close()
    finally:
        # Best effort: a failed cleanup must not mask the result (the
        # old drop was check=False for the same reason).
        try:
            _drop_scratch_db(config)
        except Exception:
            pass
    overall = bool(
        summary.get("template_sync", {}).get("ok")
        and summary["pytest"]
        and summary["pytest"].get("returncode") == 0
        and summary["mcp_contract"]
        and not summary["mcp_contract"].get("failures")
        and summary["eval"]
        and summary["eval"].get("failed", 1) == 0
    )
    summary["overall"] = "pass" if overall else "fail"
    record_verification(config, "selftest", {
        "overall": summary["overall"],
        "pytest": summary["pytest"],
        "mcp_contract": summary["mcp_contract"],
        "eval": {
            "scenarios": summary["eval"].get("scenarios"),
            "passed": summary["eval"].get("passed"),
            "failed": summary["eval"].get("failed"),
            "moves_checked": summary["eval"].get("moves_checked"),
            "failures": summary["eval"].get("failures"),
        },
    })
    return summary
