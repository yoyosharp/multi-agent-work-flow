"""MCP server — the app as an MCP server (design §2.1).

The app serves its tools and its role instructions over MCP (harness-neutral:
Claude Code and Codex both speak it). Two transports, one server:
- stdio: `workflow-app mcp` — the harness spawns it per agent session.
- streamable-http: the daemon serves it on 127.0.0.1 (config.mcp_port) —
  the always-on app the agents connect to.

State lives in the DB, so the server itself is stateless: every tool call
opens a fresh engine connection, runs, and closes it. The tool logic lives in
workflow_app.tools / workflow_app.roles / workflow_app.assembly (plain
functions over the Engine port, testable without MCP); this module only wires
them to MCP tools and resources.

Resources (design §2.4, decision #13):
- workflow://instructions/{role} — the static role template (agent_roles).
- workflow://assembled/{role} — the assembled instruction without a task
  (the plane case: template + transition table + config).
- workflow://assembled/{role}/{task_id} — the assembled instruction for a
  task (template + the task's form at its recorded version + transition
  table + config + task state).

Relay vocabulary (Layer 5 Q2, decided at build time): the relay vocabulary
survives as the notice_type / message_type vocabulary — the change feed is
the transport, the relay types are the message kinds (Q&A answer, review
verdict, gate decision, ...). The change feed itself (push) is not built in
Phase 2; the read side (get_notices / get_inbox) is.
"""

from __future__ import annotations

import ast
import functools
import inspect
import json
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from workflow_app import __version__
from workflow_app.assembly import ROLE_TOOL_NAMES, compose_assembled_instruction
from workflow_app.config import Config, load_config as load_env_config
from workflow_app.db import Engine, connect
from workflow_app.plane import (
    closecheck as _closecheck,
)
from workflow_app.plane import (
    create_task as _create_task,
)
from workflow_app.plane import (
    load_config_tool as _load_config_tool,
)
from workflow_app.plane import (
    prepare_delivery as _prepare_delivery,
)
from workflow_app.plane import (
    ratify as _ratify,
)
from workflow_app.plane import (
    release_claim as _release_claim,
)
from workflow_app.plane import (
    request_review as _request_review,
)
from workflow_app.plane import (
    spawn as _spawn,
)
from workflow_app.plane import (
    transition as _transition,
)
from workflow_app.plane import (
    update_task as _update_task,
)
from workflow_app.worker import (
    ack_decision as _ack_decision,
)
from workflow_app.worker import (
    ack_notice as _ack_notice,
)
from workflow_app.worker import (
    ask_qa as _ask_qa,
)
from workflow_app.worker import (
    claim as _claim,
)
from workflow_app.worker import (
    heartbeat as _heartbeat,
)
from workflow_app.worker import (
    liveness as _liveness,
)
from workflow_app.worker import (
    log_work as _log_work,
)
from workflow_app.worker import (
    record_review as _record_review,
)
from workflow_app.worker import (
    send_inbox as _send_inbox,
)
from workflow_app.worker import (
    submit_artifact as _submit_artifact,
)
from workflow_app.roles import boot_state as _boot_state
from workflow_app.roles import declare_role as _declare_role
from workflow_app.roles import register_agent as _register_agent
from workflow_app.health import (
    health_check as _health_check,
)
from workflow_app.health import (
    metrics as _metrics,
)
from workflow_app.health import (
    status as _status,
)
from workflow_app.decisiveness import resolve_slot as _resolve_slot
from workflow_app.pause import agent_node_id as _agent_node_id
from workflow_app.pause import pause_status as _pause_status
from workflow_app.pause import set_node_paused as _set_node_paused
from workflow_app.human import (
    fill_decision as _fill_decision,
)
from workflow_app.human import (
    release_decision as _release_decision,
)
from workflow_app.tools import (
    get_artifact as _get_artifact,
)
from workflow_app.tools import (
    get_form as _get_form,
)
from workflow_app.tools import (
    get_inbox as _get_inbox,
)
from workflow_app.tools import (
    get_notices as _get_notices,
)
from workflow_app.tools import (
    get_task as _get_task,
)
from workflow_app.tools import (
    list_forms as _list_forms,
)
from workflow_app.tools import (
    list_tasks as _list_tasks,
)


def _text(value: str | list[str] | dict[str, Any] | None) -> str | None:
    """Normalise a free-text param the MCP SDK may have pre-parsed.

    The server's pre_parse_json coerces a JSON-looking string into a
    list/dict for any field whose annotation is not exactly `str`, so a
    JSON-looking value arrives as a list/dict — normalise it back to the
    JSON string the tool takes (the submit_artifact content_ref fix,
    Phase 4). Applies to every Optional[str] free-text param (transition
    evidence, claim reason, update_task goal, request_review reviewer,
    fill_decision decided_by / expires_at).
    """
    if value is None or isinstance(value, str):
        return value
    return json.dumps(value)


# One compact example call per tool. Appended to every tool description
# (prevents the wrong call) and to every tool error that does not already
# carry one (fixes it in one retry) — agents must not need to
# reverse-engineer the contract from app source after a refusal.
TOOL_EXAMPLES = {
    "list_tasks": "list_tasks(agent_id='<your agent_id>', status='IN_PROGRESS', limit=20)",
    "health_check": "health_check()",
    "status": "status(agent_id='<your agent_id>')",
    "metrics": "metrics(agent_id='<your agent_id>')",
    "get_task": "get_task(task_id='2026-12-21-example-task', agent_id='<your agent_id>')",
    "get_artifact": "get_artifact(task_id='2026-12-21-example-task', name='manual-test-evidence.md', agent_id='<your agent_id>')",
    "get_notices": "get_notices(recipient_role='plane', agent_id='<your agent_id>', limit=20)",
    "get_inbox": "get_inbox(recipient_role='worker', agent_id='<your agent_id>', since='<boot ISO time>')",
    "list_forms": "list_forms()",
    "get_form": "get_form(form_id='feature')",
    "declare_role": "declare_role(role='worker', task_id='<task>', pid=12345, harness='claude', cwd='<repo path>')",
    "register_agent": "register_agent(pid=12345, harness='claude', role='worker', task_id='<task>')",
    "create_task": "create_task(form_id='feature', goal='<full charter text>', project_id='<project>')",
    "update_task": "update_task(task_id='<task>', goal='<revised charter text>')",
    "load_config": "load_config(project_id='<project>')  # read; add config_key+config_value to set",
    "spawn": "spawn(role='worker', task_id='<task>', phase='impl')",
    "ratify": "ratify(claim_id=42)",
    "closecheck": "closecheck(task_id='<task>', evidence={'gate_command': {'command': '<cmd>', 'exit_code': 0, 'output': '<verbatim tail>'}, 'diff': {'files': ['<path>']}, 'excerpts': []})  # recovery for an earlier phase: add phase='<earlier phase>'",
    "transition": "transition(task_id='<task>', phase='review')  # cancel: transition(task_id='<task>', to_status='CANCEL', evidence='<human order>')",
    "request_review": "request_review(task_id='<task>', phase='code-review', base_commit='<base>', head_commit='<head>')",
    "prepare_delivery": "prepare_delivery(task_id='<task>')  # task must be DONE",
    "fill_decision": "fill_decision(task_id='<task>', gate='plan-approval', verdict='APPROVE', directive='worker: claim impl and submit impl-commits', executor='worker', release=True)",
    "release_decision": "release_decision(decision_id=7)",
    "claim": "claim(task_id='<task>', phase='<current phase>', reason='<evidence>', agent_id='<your agent_id>')",
    "submit_artifact": "submit_artifact(task_id='<task>', name='plan.md', content_ref='# Plan\\n<full document text>', agent_id='<your agent_id>')",
    "release_claim": "release_claim(claim_id=42)  # re-token: release_claim(claim_id=42, resource_tokens=['src/'])",
    "log_work": "log_work(task_id='<task>', entry='<what changed>', agent_id='<your agent_id>')",
    "send_inbox": "send_inbox(task_id='<task>', recipient_role='plane', message_type='status', body={'text': '...'}, agent_id='<your agent_id>')",
    "ask_qa": "ask_qa(task_id='<task>', question='<question>', agent_id='<your agent_id>', slot_ref='Q1')",
    "resolve_slot": "resolve_slot(task_id='<task>', slot_type='Q', slot_ref='Q1', outcome='failed', summary='<what you tried>', agent_id='<your agent_id>')",
    "record_review": "record_review(review_id=9, verdict='PASS', findings=[], run_id='<run>', agent_id='<plane>')",
    "pending_area": "pending_area(action='add', source='idea', body='<text>', agent_id='<plane>')",
    "heartbeat": "heartbeat(agent_id='<your agent_id>')",
    "node_pause": "node_pause()  # read status; node_pause(paused=True) winds the node down",
    "liveness": "liveness(task_id='<task>')",
    "ack_decision": "ack_decision(inbox_id=3, agent_id='<your agent_id>')",
    "ack_notice": "ack_notice(notice_id=5, agent_id='<your agent_id>')  # bulk: ack_notice(notice_type='diff', agent_id='<your agent_id>')",
}



def _schema_accepts(schema: dict[str, Any], value: Any) -> bool:
    """Minimal JSON-schema check for TOOL_EXAMPLES values (C10).

    Covers the shapes the tool schemas actually use: anyOf, type
    (string/integer/number/boolean/object/array/null), items. Unknown
    schema shapes accept — the check exists to catch example drift
    (renamed param, wrong literal type), not to be a full validator.
    """
    if not isinstance(schema, dict) or not schema:
        return True
    if "anyOf" in schema:
        return any(_schema_accepts(option, value) for option in schema["anyOf"])
    if "oneOf" in schema:
        return any(_schema_accepts(option, value) for option in schema["oneOf"])
    kind = schema.get("type")
    if kind is None:
        return True
    if kind == "null":
        return value is None
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list) and all(
            _schema_accepts(schema.get("items") or {}, item) for item in value
        )
    if kind == "object":
        return isinstance(value, dict)
    return True


def validate_tool_example(
    name: str, example: str, input_schema: dict[str, Any]
) -> list[str]:
    """Parse one TOOL_EXAMPLES entry and validate it against the tool's
    real input schema (C10): the call must name the tool, pass only
    known parameters (keyword form), include every required parameter,
    and every literal value must fit its parameter schema. Returns
    failure strings; empty = valid. A trailing ``# comment`` may carry
    a second form and is not parsed.
    """
    failures: list[str] = []
    code = example.split("  #", 1)[0].strip()
    try:
        call = ast.parse(code, mode="eval").body
    except SyntaxError as exc:
        return [f"example for {name!r} does not parse: {exc}"]
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        return [f"example for {name!r} is not a plain call: {example!r}"]
    if call.func.id != name:
        failures.append(
            f"example for {name!r} calls {call.func.id!r} instead")
    if call.args:
        failures.append(f"example for {name!r} uses positional arguments")
    properties = input_schema.get("properties") or {}
    required = set(input_schema.get("required") or [])
    passed: set[str] = set()
    for keyword in call.keywords:
        if keyword.arg is None:
            failures.append(f"example for {name!r} uses **kwargs")
            continue
        passed.add(keyword.arg)
        if keyword.arg not in properties:
            failures.append(
                f"example for {name!r} passes unknown parameter "
                f"{keyword.arg!r} (known: {sorted(properties)})")
            continue
        try:
            value = ast.literal_eval(keyword.value)
        except (ValueError, SyntaxError):
            failures.append(
                f"example for {name!r} parameter {keyword.arg!r} is not "
                "a literal — use a concrete placeholder value")
            continue
        if not _schema_accepts(properties[keyword.arg], value):
            failures.append(
                f"example for {name!r} parameter {keyword.arg!r} value "
                f"{value!r} does not fit schema {properties[keyword.arg]}")
    missing = required - passed
    if missing:
        failures.append(
            f"example for {name!r} omits required parameter(s) "
            f"{sorted(missing)}")
    return failures

# Refusal -> legal route backstop (trap 10, 2026-12-24).
_LEGAL_ROUTES = (
    ("already holds", "plane release_claim(claim_id=<id>) or re-token "
     "release_claim(claim_id=<id>, resource_tokens=[...]), then claim again"),
    ("cannot move backward", "forward transition; reopen DONE->IN_PROGRESS "
     "evidence=<CR>; delegation fix-handling->adjudication "
     "evidence=<delegation order>"),
    ("no-fix-worker", "route fix to the live worker via fill_decision "
     "gate='fix-routing' routed_to=<worker>; for review use "
     "request_review(...), dispatch your harness-native review-subagent, "
     "then record_review(..., run_id=..., agent_id=...)"),
    ("no holding claim", "claim the task's current phase first "
     "(plane transitions the phase pointer first)"),
    ("inline only", "submit full document text inline as content_ref"),
)

F = TypeVar("F", bound=Callable[..., Any])


def _surface_errors(
    fn: F, error_type: type[Exception] = ToolError
) -> F:
    """Convert a tool/resource failure into an error carrying the message.

    The MCP SDK surfaces only ToolError text (tools) / ResourceError
    text (resources) to the caller; any other exception arrives as a
    bare "Error executing tool X" with the reason swallowed (first-day
    finding, 2026-12-17: RoleError / ValueError text existed
    server-side and agents burned forensic calls re-deriving it).
    Every tool and resource is wrapped so the refusal reason the app
    computed is the reason the caller reads.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (ToolError, ResourceError):
            raise
        except Exception as exc:  # noqa: BLE001 — message must reach caller
            message = str(exc).strip()
            if not message:
                message = type(exc).__name__
            example = TOOL_EXAMPLES.get(fn.__name__)
            if example and "example:" not in message.lower():
                message = f"{message} | correct use — example: {example}"
            # Trap 10: a refusal must name the legal route, not only the
            # correct call shape. Domain refusals carry their route; this
            # backstop covers the known deadlock shapes if one slips.
            if "legal route" not in message.lower():
                for marker, route in _LEGAL_ROUTES:
                    if marker in message.lower():
                        message = f"{message} | legal route: {route}"
                        break
            raise error_type(message) from exc

    return wrapper  # type: ignore[return-value]


@contextmanager
def _engine(config: Config) -> Iterator[Engine]:
    # The MCP version gate (design §2.5, item 6): when closed, the server
    # refuses to serve — every tool and resource call fails, which is also
    # a failed health check (a failed MCP call counts as one). The board
    # is unaffected (it does not go through this gate).
    _require_version_gate()
    engine = connect(config.db_dsn)
    try:
        yield engine
    finally:
        engine.close()


# -- MCP version gate (design §2.5, item 6) --------------------------------
#
# No auto-update, no boot refusal, no notification: the MCP server refuses
# to serve when its version is lower than the version recorded in the DB
# (app_meta.app_version, recorded by `update`). The check runs at MCP
# startup and on every app heartbeat cycle. The gate defaults to OPEN
# (serving) until a check closes it, so a server that never checks still
# serves — the same as today's behavior. The board still works, so the
# operator sees the mismatch there (General info tab).

_VERSION_GATE_LOCK = threading.Lock()
_VERSION_GATE_OPEN = True
_VERSION_GATE_REASON: str | None = None


def _parse_version(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in str(value).strip().split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts) if parts else (0,)


def check_mcp_version(engine: Engine) -> dict[str, Any]:
    """Compare this server's version with app_meta.app_version.

    Closes the gate when the server is behind the DB; opens it otherwise
    (equal or ahead serves). A missing app_version row or an unreadable
    DB leaves the gate as it is — the check never kills the server.
    Returns the check result.
    """
    global _VERSION_GATE_OPEN, _VERSION_GATE_REASON
    try:
        row = engine.fetchone(
            "SELECT meta_value FROM app_meta WHERE meta_key = 'app_version'"
        )
    except Exception:  # noqa: BLE001 — the DB is unreachable; leave the gate
        return {"checked": False, "server_version": __version__,
                "db_version": None, "gate_open": _VERSION_GATE_OPEN}
    db_version = row["meta_value"] if row is not None else None
    if db_version is None:
        return {"checked": False, "server_version": __version__,
                "db_version": None, "gate_open": _VERSION_GATE_OPEN}
    behind = _parse_version(__version__) < _parse_version(db_version)
    with _VERSION_GATE_LOCK:
        if behind:
            _VERSION_GATE_OPEN = False
            _VERSION_GATE_REASON = (
                f"this MCP server is version {__version__}, behind the "
                f"version recorded in the DB ({db_version}) — update the app"
            )
        else:
            _VERSION_GATE_OPEN = True
            _VERSION_GATE_REASON = None
    return {"checked": True, "server_version": __version__,
            "db_version": db_version, "gate_open": not behind}


def _require_version_gate() -> None:
    """Raise when the version gate is closed (the server refuses to serve)."""
    with _VERSION_GATE_LOCK:
        open_ = _VERSION_GATE_OPEN
        reason = _VERSION_GATE_REASON
    if not open_:
        raise RuntimeError(
            "MCP server refuses to serve: " + (reason or "version behind the DB")
        )


def version_gate_state() -> dict[str, Any]:
    """The gate's current state (for tests and the board's General info tab)."""
    with _VERSION_GATE_LOCK:
        return {"gate_open": _VERSION_GATE_OPEN, "reason": _VERSION_GATE_REASON,
                "server_version": __version__}


def _local_node_id(engine: Engine, run_dir: str) -> str | None:
    """The node this MCP server runs on (install's node_id file), so an
    agent that cannot know its node_id still registers on the right node
    for queue wake and plane uniqueness. Only when that node exists in
    the connected DB (a scratch DB has no such node — stay unscoped)."""
    try:
        value = (Path(run_dir) / "node_id").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not value:
        return None
    row = engine.fetchone("SELECT 1 AS ok FROM nodes WHERE node_id = %s", (value,))
    return value if row is not None else None


def build_server(
    config: Config | None = None, role: str | None = None
) -> MCPServer:
    """Build the MCP server (tools + resources) for the given config.

    role=None serves every tool (daemon HTTP / plain stdio: the caller's
    role is unknown at connect time, declared later). A known role
    registers only ROLE_TOOL_NAMES[role] — context-tax trim: the
    session never pays schema chars for tools its role cannot call.
    Filtering is exposure only; require_role still enforces per call.
    """
    if role is not None and role not in ROLE_TOOL_NAMES:
        raise ValueError(
            f"unknown MCP role filter {role!r} "
            f"(known: {sorted(ROLE_TOOL_NAMES)}; omit for all tools)")
    cfg = config or load_env_config()

    # Unknown-parameter refusal (C9): the MCP SDK's argument model
    # silently drops unexpected kwargs, so a guessed parameter looked
    # like a successful call (the closecheck phase= class). Middleware
    # sees the raw params before validation; a call naming a parameter
    # the tool does not take is refused by name, with the correct-use
    # example, and the tool body never runs.
    tool_params: dict[str, set[str]] = {}

    async def _refuse_unknown_params(ctx: Any, call_next: Any) -> Any:
        if ctx.method == "tools/call" and ctx.params:
            name = ctx.params.get("name")
            arguments = ctx.params.get("arguments") or {}
            known = tool_params.get(name) if isinstance(name, str) else None
            if known is not None and isinstance(arguments, dict):
                unknown = sorted(set(arguments) - known)
                if unknown:
                    from mcp_types import CallToolResult, TextContent

                    example = TOOL_EXAMPLES.get(str(name), "")
                    text = (
                        f"unknown parameter(s) {unknown} for tool {name!r} "
                        f"— known parameters: {sorted(known)}; the call "
                        "was refused, nothing ran"
                    )
                    if example:
                        text += f" | correct use — example: {example}"
                    return CallToolResult(
                        content=[TextContent(type="text", text=text)],
                        is_error=True,
                    )
        return await call_next(ctx)

    server = MCPServer(
        name="workflow-app",
        version=__version__,
        middleware=[_refuse_unknown_params],
        instructions=(
            "The v7 workflow application. The plane orchestrates; the app "
            "provides the tools. Connect, load your role instructions from "
            "workflow://instructions/<role>, call declare_role, then work "
            "through the tools."
        ),
    )

    def tool() -> Callable[[F], F]:
        """@server.tool() with error surfacing (see _surface_errors)."""

        def register(fn: F) -> F:
            if role is not None and fn.__name__ not in ROLE_TOOL_NAMES[role]:
                return fn  # not exposed to this role; schema never sent
            tool_params[fn.__name__] = set(inspect.signature(fn).parameters)
            example = TOOL_EXAMPLES.get(fn.__name__)
            if example and "Example:" not in (fn.__doc__ or ""):
                fn.__doc__ = f"{(fn.__doc__ or '').strip()} Example: {example}."
            return server.tool()(_surface_errors(fn))

        return register

    def resource(uri: str) -> Callable[[F], F]:
        """@server.resource(uri) with error surfacing."""

        def register(fn: F) -> F:
            return server.resource(uri)(_surface_errors(fn, ResourceError))

        return register

    # -- Resources ---------------------------------------------------------
    @resource("workflow://instructions/{role}")
    def role_instructions(role: str) -> str:
        """The static role instruction template for a role."""
        with _engine(cfg) as engine:
            row = engine.fetchone(
                "SELECT template FROM agent_roles WHERE name = %s", (role,)
            )
        if row is None:
            raise ValueError(f"no such role: {role!r}")
        return row["template"]

    @resource("workflow://assembled/{role}")
    def assembled_no_task(role: str) -> str:
        """The assembled instruction for a role (no task — the plane case)."""
        with _engine(cfg) as engine:
            return compose_assembled_instruction(engine, role)

    @resource("workflow://assembled/{role}/{task_id}")
    def assembled_for_task(role: str, task_id: str) -> str:
        """The assembled instruction for a role on a task (undeclared caller unscoped)."""
        with _engine(cfg) as engine:
            return compose_assembled_instruction(engine, role, task_id)

    @resource("workflow://assembled/{role}/{task_id}/{agent_id}")
    def assembled_for_task_scoped(role: str, task_id: str, agent_id: str) -> str:
        """Assembled instruction, project-scoped to caller's declared project (helper exempt)."""
        with _engine(cfg) as engine:
            return compose_assembled_instruction(engine, role, task_id, agent_id)

    # -- Read tools ---------------------------------------------------------
    @tool()
    def list_tasks(
        status: str | None = None,
        form_id: str | None = None,
        project_id: str | None = None,
        after_id: str | None = None,
        since: str | None = None,
        limit: int | None = None,
        agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List tasks, filtered by status / form / project, cursor-paginated. Pass your agent_id: reads are scoped to your declared project, and an explicit other project_id is refused as a cross-project read."""
        with _engine(cfg) as engine:
            return _list_tasks(engine, status, form_id, project_id, after_id, since, limit, agent_id)

    @tool()
    def health_check() -> dict[str, Any]:
        """Server health: app + DB alive, last sync, queue depth. Any
        agent/node may call it — no role requirement (it is the allowance
        the plane-side watcher uses when the app may be down)."""
        with _engine(cfg) as engine:
            return _health_check(engine)

    @tool()
    def status(
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Live counts: tasks by status, agents by role, pending notices,
        HELD decisions, HELD inbox entries. Plane: scoped to your declared project. Worker: your own declared task plus global (task-less) rows only. Helper: exempt."""
        with _engine(cfg) as engine:
            return _status(engine, agent_id)

    @tool()
    def metrics(
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Token / phase / gate metrics computed from the DB (claims, reviews,
        decisions, tasks, the audit trail). The operator's view (plane-only), scoped to your declared project."""
        with _engine(cfg) as engine:
            return _metrics(engine, agent_id)

    @tool()
    def get_task(task_id: str, agent_id: str | None = None) -> dict[str, Any]:
        """One task's full story: task, form and version, phase, claim, gate verdicts. Pass your agent_id: another project's task is refused as a cross-project read."""
        with _engine(cfg) as engine:
            return _get_task(engine, task_id, agent_id)

    @tool()
    def get_artifact(
        task_id: str, name: str, agent_id: str | None = None
    ) -> dict[str, Any]:
        """Read one artifact's full BODY (latest version) — the evidence-read
        route for verification-before-adjudication. Cross-project reads refused
        by name. A missing-artifact refusal is meaningful: never adjudicate a
        close on narrative alone."""
        with _engine(cfg) as engine:
            return _get_artifact(engine, task_id, name, agent_id)

    @tool()
    def get_notices(
        recipient_role: str | None = None,
        after_id: int | None = None,
        since: str | None = None,
        limit: int | None = None,
        notice_id: int | None = None,
        agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Pending-only notices, cursor-paginated. Reading does not consume them — ack what you acted on with ack_notice so it leaves the pending set. Spawn notices are adapter work orders, never acked. Scope catch-up with since=<boot time> and recipient_role=<your role>. List bodies are previews (body_preview/body_truncated/body_bytes); pass notice_id for one row's full body. Pass your agent_id: plane reads are scoped to the declared project; worker reads to your own declared task plus global (task-less) rows; helper is exempt."""
        with _engine(cfg) as engine:
            return _get_notices(engine, recipient_role, after_id, since, limit, notice_id, agent_id)

    @tool()
    def get_inbox(
        recipient_role: str | None = None,
        after_id: int | None = None,
        since: str | None = None,
        limit: int | None = None,
        status: str | None = None,
        inbox_id: int | None = None,
        agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Inbox rows, cursor-paginated, PENDING by default (HELD + RELEASED, not yet acked). CONSUMED history is opt-in: status="CONSUMED" or status="ALL" — never walk it on catch-up; scope catch-up with since=<boot time> and recipient_role=<your role>. List bodies are previews (body_preview/body_truncated/body_bytes); pass inbox_id for one row's full body. Ack what you acted on with ack_decision so it leaves the pending set. Pass your agent_id: plane reads are scoped to the declared project; worker reads to your own declared task plus global (task-less) rows; helper is exempt."""
        with _engine(cfg) as engine:
            return _get_inbox(engine, recipient_role, after_id, since, limit, status, inbox_id, agent_id)

    @tool()
    def list_forms() -> list[dict[str, Any]]:
        """One summary row per (form_id, form_version): id, versions, phase/gate names."""
        with _engine(cfg) as engine:
            return _list_forms(engine)

    @tool()
    def get_form(form_id: str, form_version: int | None = None) -> dict[str, Any]:
        """The full form row. form_version None = the registry's latest version."""
        with _engine(cfg) as engine:
            return _get_form(engine, form_id, form_version)

    # -- Role identity ------------------------------------------------------
    @tool()
    def declare_role(
        role: str,
        task_id: str | None = None,
        pid: int | None = None,
        harness: str | None = None,
        node_id: str | None = None,
        cmdline: str | None = None,
        project_id: str | None = None,
        cwd: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Declare this session's role. Re-declaring a DIFFERENT role is blocked. A plane declares with project_id to claim the project it manages (or cwd, resolved to the project via the registered repo locations); a worker declares with task_id — the task it will claim. Codex sessions pass session_id (thread UUID) so the daemon can queue wake messages into the session. Helper cannot be declared: it is human-declarable only (the human binds the session pid from the board or CLI)."""
        with _engine(cfg) as engine:
            if node_id is None:
                node_id = _local_node_id(engine, cfg.run_dir)
            row = _declare_role(engine, role, task_id, pid, harness, node_id, cmdline, project_id, cwd, session_id)
            boot = _boot_state(engine, row)
        return {**_serialise_agent(row), "boot": boot}

    @tool()
    def register_agent(
        agent_id: str | None = None,
        pid: int | None = None,
        harness: str | None = None,
        role: str | None = None,
        task_id: str | None = None,
        node_id: str | None = None,
        cmdline: str | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Register a running agent (spawn, rejoin, or after app restart). Idempotent. Codex sessions pass session_id (thread UUID) for daemon queue wake."""
        with _engine(cfg) as engine:
            if node_id is None:
                node_id = _local_node_id(engine, cfg.run_dir)
            row = _register_agent(engine, agent_id, pid, harness, role, task_id, node_id, cmdline, project_id, session_id)
        return _serialise_agent(row)

    # -- Plane tools (Phase 3) ----------------------------------------------
    @tool()
    def create_task(
        form_id: str,
        goal: str | list[str] | dict[str, Any],
        project_id: str,
        task_id: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a task under a form (plane-only). Status PLANNED, phase = the form's first phase.

        The charter rides in goal: pass the full charter text (goal,
        scope plus exclusions, falsifiable criteria, gates, definition
        of done) as goal — a plain string, or a list of charter lines
        (stored as JSON text). Intake + charter are plane-owned: the
        plane gathers requirement + context, submits intake.md and
        brief-impl.md via submit_artifact on plane-actor phases, writes
        the full charter into goal, then transitions. Workers start at a
        later phase and read the prepared requirements only.
        """
        with _engine(cfg) as engine:
            return _create_task(engine, form_id, _text(goal) or "", project_id, task_id, agent_id)

    @tool()
    def update_task(
        task_id: str,
        goal: str | list[str] | dict[str, Any] | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Plane-only update of a task row (goal only; status/phase go through transition).

        The charter rides in goal: replace the full charter text here
        (plain string, or a list of charter lines stored as JSON
        text). Intake + charter are plane-owned: the plane prepares
        intake.md and brief-impl.md via submit_artifact on plane-actor
        phases and writes the charter here; workers start later and read
        the prepared requirements only. Never write .history/.
        """
        with _engine(cfg) as engine:
            return _update_task(engine, task_id, _text(goal), agent_id)

    @tool()
    def load_config(
        project_id: str | None = None,
        config_key: str | None = None,
        config_value: Any = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Load / apply configuration without restarting the app (plane-only). config_key='project_notes' with project_id appends standing project guidance (deduped, capped) delivered to every agent in the project via declare_role boot_state."""
        with _engine(cfg) as engine:
            return _load_config_tool(engine, project_id, config_key, config_value, agent_id)

    @tool()
    def spawn(
        role: str,
        task_id: str,
        phase: str,
        agent_id: str | None = None,
        review_id: int | None = None,
        worker_id: str | None = None,
    ) -> dict[str, Any]:
        """Spawn a WORKER for a task phase (plane-only; keeps no-fix-worker). HUMAN ORDER ONLY: call this only when the human explicitly ordered a spawn — handoff is not spawn, and no live worker / a worker phase waiting is NOT authorization (auto-spawn config may come later; none now). Without an order: route the live worker if one owns the task, else surface to the human and wait. The phase's actor must be 'worker': feature intake/charter are plane-owned, so spawn is refused there. There is no reviewer role: role='reviewer' is refused — use request_review, dispatch your harness-native review-subagent, then call record_review. worker_id names the intended worker: a dead/unknown named worker returns a warning."""
        with _engine(cfg) as engine:
            return _spawn(engine, role, task_id, phase, agent_id,
                          review_id=review_id, worker_id=worker_id)

    @tool()
    def ratify(
        claim_id: int,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Mechanical ratification of a claim (plane-only). Fail-closed; the previous phase's stored close-evidence is re-verified mechanically."""
        with _engine(cfg) as engine:
            return _ratify(engine, claim_id, agent_id)

    @tool()
    def release_claim(
        claim_id: int,
        resource_tokens: list[str] | None = None,
        reason: str | list[str] | dict[str, Any] | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Release or re-token a holding claim (plane-only, audited). No resource_tokens: claim RELEASED. With resource_tokens: tokens replaced in place (delegated-fix worktree route). Worker is notified via claim_change."""
        with _engine(cfg) as engine:
            return _release_claim(engine, claim_id, resource_tokens,
                                  _text(reason), agent_id)

    @tool()
    def closecheck(
        task_id: str,
        evidence: dict[str, Any] | None = None,
        agent_id: str | None = None,
        phase: str | None = None,
    ) -> dict[str, Any]:
        """Verify submitted close evidence mechanically (plane-only). The agent runs the gate command and submits the verbatim output, diff and excerpts; the app never runs project code. phase defaults to the current phase; an earlier phase may be targeted to record missing tool-check evidence (recovery), a later phase is refused."""
        with _engine(cfg) as engine:
            return _closecheck(engine, task_id, evidence, agent_id, phase)

    @tool()
    def transition(
        task_id: str,
        phase: str | None = None,
        evidence: str | list[str] | dict[str, Any] | None = None,
        to_status: str | None = None,
        agent_id: str | None = None,
        human_order: bool = False,
    ) -> dict[str, Any]:
        """Move task phase (plane). Cancel: human-order only, overrides gates/claims/pause/park, audited; transition(to_status='CANCEL', evidence='<verbatim human order>', human_order=True). Agents surface, never block."""
        with _engine(cfg) as engine:
            return _transition(engine, task_id, phase, _text(evidence), to_status, agent_id, human_order)

    @tool()
    def request_review(
        task_id: str,
        phase: str,
        reviewer: str | list[str] | dict[str, Any] | None = None,
        agent_id: str | None = None,
        base_commit: str | None = None,
        head_commit: str | None = None,
        step_id: str | None = None,
        previous_review_id: int | None = None,
        human_order: bool = False,
    ) -> dict[str, Any]:
        """Reserve review-subagent assignment (plane-only, review-subagent actor phases; human_order=True only on human's explicit mid-run review order, audited). Diff anchor base/head required form v2."""
        with _engine(cfg) as engine:
            return _request_review(engine, task_id, phase, _text(reviewer), agent_id, base_commit, head_commit, step_id, previous_review_id, human_order)

    @tool()
    def prepare_delivery(
        task_id: str,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Compute the cherry-pick list and run the §3.3 pre-flight (plane-only)."""
        with _engine(cfg) as engine:
            return _prepare_delivery(engine, task_id, agent_id)

    # -- Human / UI tools (Phase 5) -----------------------------------------
    @tool()
    def fill_decision(
        task_id: str,
        gate: str,
        verdict: str,
        decided_by: str | list[str] | dict[str, Any] | None = None,
        expires_at: str | list[str] | dict[str, Any] | None = None,
        release: bool = False,
        agent_id: str | None = None,
        routed_to: str | None = None,
        directive: str | list[str] | dict[str, Any] | None = None,
        executor: str | None = None,
        directive_phase: str | None = None,
    ) -> dict[str, Any]:
        """Fill a human gate decision (plane-only on the MCP side; the board calls it as an unregistered caller). The decision starts HELD; with release=True it is filled AND released in one step (the board's Submit). routed_to (fix-routing) names the worker agent_id: a dead/stale routed_to is refused by name. directive is an optional duty riding the decision, scoped to one named executor (role or agent_id; routed_to counts): unnamed executor, a worker duty anchored to a phase the worker cannot claim (the plane phase pointer stays plane-side, never in the worker instruction), a duty anchored to a review-subagent phase, and a stale artifact-state claim are refused by name; the inbox entry goes to the executor's role only."""
        with _engine(cfg) as engine:
            return _fill_decision(engine, task_id, gate, verdict,
                                  decided_by=_text(decided_by),
                                  expires_at=_text(expires_at),
                                  release=release, agent_id=agent_id,
                                  routed_to=routed_to,
                                  directive=_text(directive),
                                  executor=executor,
                                  directive_phase=directive_phase)

    @tool()
    def release_decision(
        decision_id: int,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Release a HELD decision (plane-only on the MCP side). Expiry + re-check before execution; the decision and its linked inbox entry both become RELEASED."""
        with _engine(cfg) as engine:
            return _release_decision(engine, decision_id, agent_id)

    # -- Worker tools (Phase 4) ---------------------------------------------
    @tool()
    def claim(
        task_id: str,
        phase: str,
        resource_tokens: list[str] | None = None,
        reason: str | list[str] | dict[str, Any] | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Claim one phase of one task (worker-only, worker-actor phases only). The DECLARE: granted atomically (DECLARED) or DENIED with a reason. Phase-actor refusal: feature intake/charter are plane-owned, so the worker cannot claim them — read the prepared requirements via get_task/get_artifact and claim the later worker-actor phase. Contract: agent_id (from declare_role) is mandatory — omitting it derives the caller as plane and the claim is refused; phase must equal the task's current phase pointer (the plane transitions the task to the phase first); reason is required (the evidence); resource_tokens are your write-domain path tokens (e.g. ["src/feature/"]) — pass at least one, or omit them and the app defaults to a task token (guard rule 3, your worktree, is then the domain)."""
        with _engine(cfg) as engine:
            return _claim(engine, task_id, phase, resource_tokens, _text(reason), agent_id)

    @tool()
    def submit_artifact(
        task_id: str,
        name: str,
        phase: str | None = None,
        content_ref: str | list[str] | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Submit a document artifact for a phase (worker; plane on plane-actor phases). Document artifacts are inline only: content_ref is the full multiline document text, never a file path (worktree files are wiped at delivery). On a worker-actor phase the worker must hold a claim for the task + phase; the current-phase claim holder may also backfill a missing earlier-phase artifact or supersede an existing earlier report/evidence document (report-impl.md/report-test.md/evidence-api.md/manual-test-evidence*.md) when a finding targets its text — that repair never flips WAITING_FOR_REVIEW, the current phase closes with its own artifacts (fix-commits last). On a plane-actor phase (feature intake/charter) the plane submits directly for the current phase — the plane prepares intake.md/brief-impl.md, workers read them only. Commit-list artifacts (impl-commits, fix-commits, test-commits) take the SHAs as a list or as a JSON array string. Size budget: artifact_budget_chars, charter line overrides project, project overrides global — warn, not refusal: an over-budget artifact still records with a warning naming size vs budget; trim and resubmit, or keep only when evidence load requires it and say so in the artifact."""
        # The MCP SDK pre-parses a JSON-looking string into a list for any
        # field whose annotation is not exactly `str` (pre_parse_json), so
        # a commit list sent as '["abc123"]' arrives as ['abc123'] — accept
        # the list and normalise it back to the JSON array string the
        # worker tool takes.
        if isinstance(content_ref, list):
            content_ref = json.dumps(content_ref)
        with _engine(cfg) as engine:
            return _submit_artifact(engine, task_id, name, phase, content_ref, agent_id)

    @tool()
    def log_work(
        task_id: str,
        entry: str,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a worklog entry (worker-only). The entry is the second liveness signal."""
        with _engine(cfg) as engine:
            return _log_work(engine, task_id, entry, agent_id)

    @tool()
    def send_inbox(
        task_id: str,
        recipient_role: str,
        message_type: str,
        body: dict[str, Any] | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Send an inbox message (worker-only). The entry starts HELD."""
        with _engine(cfg) as engine:
            return _send_inbox(engine, task_id, recipient_role, message_type, body, agent_id)

    @tool()
    def ask_qa(
        task_id: str,
        question: str,
        agent_id: str | None = None,
        slot_ref: str | None = None,
        human_trigger: str | None = None,
    ) -> dict[str, Any]:
        """Ask a question (worker + plane on plane-owned phases; review-subagent has no tools). The entry starts OPEN, answer NULL. Decisiveness (form v1): surfacing a Qn is refused unless worker + plane failed attempts are on record for slot_ref (resolve_slot) or human_trigger='human-only-info'; the plane on a plane-actor phase (feature intake/charter requirement gathering) asks the human directly."""
        with _engine(cfg) as engine:
            return _ask_qa(engine, task_id, question, agent_id,
                           slot_ref=slot_ref, human_trigger=human_trigger)

    @tool()
    def resolve_slot(
        task_id: str,
        slot_type: str,
        slot_ref: str,
        outcome: str,
        summary: str,
        resolution: str | None = None,
        evidence: str | None = None,
        confidence: str | None = None,
        human_trigger: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Decisiveness slot record (worker + plane; Fn authored by review-subagent via record_review). outcome='failed' records your attempt; 'resolved' self-resolves with evidence + confidence (low/medium/high) into the ledger — refused when you authored the slot (author never fills its own); 'escalate' surfaces to the human, refused unless worker + plane failed attempts are on record or a declared human trigger applies. Human fill is never refused."""
        with _engine(cfg) as engine:
            return _resolve_slot(engine, task_id, slot_type, slot_ref,
                                 outcome, summary, resolution, evidence,
                                 confidence, human_trigger, agent_id)

    @tool()
    def record_review(
        review_id: int,
        verdict: str,
        findings: list[dict[str, Any]] | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
        base_commit: str | None = None,
        head_commit: str | None = None,
    ) -> dict[str, Any]:
        """Record review-subagent verdict (plane-called, run_id provenance, diff anchor). Findings author Fn as review-subagent:<run>. Severity derivation is mechanical: open BLOCKER/MAJOR => FAIL; MINOR/LOW/INFO => PASS+Fn; contested/waiver Fn must be filled_by a settler before PASS — a PASS contradicting the derivation is refused."""
        with _engine(cfg) as engine:
            return _record_review(engine, review_id, verdict, findings, agent_id, run_id, base_commit, head_commit)

    @tool()
    def pending_area(action: str, body: str | None = None, source: str = "idea", pending_id: int | None = None, decision: str | None = None, project_id: str | None = None, duplicate_of: int | None = None, agent_id: str | None = None) -> dict[str, Any]:
        """Pending area (pre-task pool): action add/list/promote/dismiss/hold/duplicate. Promote creates intake task with provenance; nothing auto-promotes."""
        from workflow_app.pending import add_pending, list_pending, decide_pending
        with _engine(cfg) as engine:
            if action == "add": return add_pending(engine, body or "", source=source, author=agent_id, project_id=project_id, actor=agent_id or "plane")
            if action == "list": return {"items": list_pending(engine, project_id=project_id)}
            if pending_id is None: raise ValueError("pending_area decision needs pending_id")
            return decide_pending(engine, pending_id, decision or action, actor=agent_id or "human", duplicate_of=duplicate_of, project_id=project_id)

    @tool()
    def heartbeat(
        agent_id: str | None = None,
        held: bool | None = None,
        handoff: str | None = None,
        successor_note: str | None = None,
        eta_seconds: int | None = None,
        awaiting: str | None = None,
    ) -> dict[str, Any]:
        """Heartbeat; eta_seconds+awaiting registers an ETA wake point for a parallel wait (extend while running, 0 clears); shutdown: finish atomic step, clear cron, heartbeat(held=true,handoff=...,successor_note=<plane>) records handoff, sets node pause, removes registry row."""
        with _engine(cfg) as engine:
            return _heartbeat(engine, agent_id, held=held, handoff=handoff, successor_note=successor_note, eta_seconds=eta_seconds, awaiting=awaiting)

    @tool()
    def node_pause(
        paused: bool | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Node pause (plane-only): paused=true winds every agent on your node down cleanly (prepare for update / machine shutdown — claim/transition/spawn are refused while paused, finishing-step writes stay open); paused=false resumes; omit paused to read the per-agent working/held/stale status. The flag is in the DB and survives a daemon restart."""
        with _engine(cfg) as engine:
            from workflow_app.roles import require_role

            require_role(engine, agent_id, "plane")
            node_id = _agent_node_id(engine, agent_id)
            if not node_id:
                raise ValueError(
                    "node_pause needs a declared plane with a node — "
                    "declare_role first (or use the board / "
                    "`workflow-app pause` CLI)")
            if paused is None:
                return _pause_status(engine, node_id)
            return _set_node_paused(engine, node_id, paused,
                                    agent_id or "plane")

    @tool()
    def liveness(
        agent_id: str | None = None,
        task_id: str | None = None,
        caller_id: str | None = None,
    ) -> dict[str, Any]:
        """Check an agent's liveness (plane + worker). Two signals: heartbeat age and worklog time."""
        with _engine(cfg) as engine:
            return _liveness(engine, agent_id, task_id, caller_id)

    @tool()
    def ack_decision(
        inbox_id: int,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Acknowledge an inbox entry addressed to your role — it becomes CONSUMED and leaves the pending set. Pass your declared agent_id (omitting it derives you as the plane). Plain messages ack directly from HELD; gate-decision entries only after RELEASED (human release first), and acking one also consumes the decision. Acking another role's entry is refused. Ack what you acted on."""
        with _engine(cfg) as engine:
            return _ack_decision(engine, inbox_id, agent_id)

    @tool()
    def ack_notice(
        notice_id: int | None = None,
        notice_type: str | None = None,
        before: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        """Acknowledge notice(s) addressed to your role — they leave the pending set, so wakes with nothing pending are blocked by the wake-gate again. Single: notice_id. Bulk: notice_type and/or before (ISO timestamp), e.g. ack_notice(notice_type='diff') clears a migration-era backlog in one call; bulk needs at least one filter. Pass your declared agent_id (omitting it derives you as the plane). Spawn notices are refused/excluded: work orders the adapter consumes. Ack what you acted on, same discipline as ack_decision."""
        with _engine(cfg) as engine:
            return _ack_notice(engine, notice_id, notice_type, before, agent_id)

    return server


def _serialise_agent(row: dict[str, Any]) -> dict[str, Any]:
    from workflow_app.tools import _serialise

    return _serialise(row)


def serve_stdio(config: Config | None = None, role: str | None = None) -> None:
    """Run the MCP server over stdio (the harness spawns it per session).

    role (or WORKFLOW_MCP_ROLE) filters the exposed tools to that
    role's set; unset serves all tools, as before.
    """
    import os

    cfg = config or load_env_config()
    _check_version_at_startup(cfg)
    build_server(cfg, role=role or os.environ.get("WORKFLOW_MCP_ROLE") or None).run(
        transport="stdio")


def serve_http(config: Config | None = None) -> None:
    """Run the MCP server over streamable HTTP on 127.0.0.1 (the daemon's shape)."""
    cfg = config or load_env_config()
    _check_version_at_startup(cfg)
    build_server(cfg).run(transport="streamable-http", host=cfg.board_host, port=cfg.mcp_port)


def _check_version_at_startup(config: Config) -> None:
    """The MCP version check at startup (design §2.5, item 6).

    Best-effort: a DB that is unreachable at startup leaves the gate
    open — there is no boot refusal, and the heartbeat loop re-checks
    every cycle once the DB is reachable.
    """
    try:
        engine = connect(config.db_dsn)
        try:
            check_mcp_version(engine)
        finally:
            engine.close()
    except Exception:  # noqa: BLE001 — no boot refusal on a DB outage
        pass
