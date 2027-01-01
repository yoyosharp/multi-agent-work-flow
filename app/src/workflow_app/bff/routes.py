"""Các route đọc của Board BFF — mỏng: parse, gọi board_views, map DTO."""

from __future__ import annotations

from contextlib import contextmanager
import asyncio
from pathlib import Path
from typing import Any, Iterator

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

import workflow_app.board_views as bv
from workflow_app.board_views.errors import (
    BoardDbUnavailableError,
    is_db_connection_error,
)
from workflow_app.board_views.queries import to_epoch
from workflow_app.bff import schemas
from workflow_app.bff import sse
from workflow_app.bff.errors import BffHttpError
from workflow_app.bff.serialise import epochify
from workflow_app.db import Engine

# Phản hồi lỗi hợp đồng cho mọi route (một hình dạng lỗi duy nhất).
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": schemas.ErrorResponse, "description": "bad_request"},
    403: {
        "model": schemas.ErrorResponse,
        "description": "host_refused / origin_refused / csrf_failed",
    },
    404: {"model": schemas.ErrorResponse, "description": "not_found"},
    409: {
        "model": schemas.ErrorResponse,
        "description": "refused / stale_slot / node_not_registered",
    },
    413: {
        "model": schemas.ErrorResponse,
        "description": "body cap (additive: bad_request, Fn for contract v2)",
    },
    422: {"model": schemas.ErrorResponse, "description": "validation_error"},
    503: {"model": schemas.ErrorResponse, "description": "db_unavailable"},
}

router = APIRouter(prefix="/api/board/v1", responses=ERROR_RESPONSES)


# ---------------------------------------------------------------------------
# Khai báo tham số truy vấn cho OpenAPI (Step 0 — review 311 MINOR).
#
# Chỉ là khai báo tài liệu: việc parse/clamp/422 vẫn nằm nguyên trong
# handler (``_parse_positive``, ``_parse_limit``, ``_summary_range``).
# ``openapi_extra={"parameters": [...]}`` chỉ thêm tham số query; tham số
# path do FastAPI tự sinh (khai báo thêm sẽ bị trùng trên 0.168.5).
# ---------------------------------------------------------------------------


def _q_int(
    name: str,
    *,
    default: int,
    minimum: int = 1,
    maximum: int | None = None,
    description: str = "",
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "integer",
        "minimum": minimum,
        "default": default,
    }
    if maximum is not None:
        schema["maximum"] = maximum
    param: dict[str, Any] = {
        "name": name,
        "in": "query",
        "required": False,
        "schema": schema,
    }
    if description:
        param["description"] = description
    return param


def _q_str(
    name: str,
    *,
    default: str | None = None,
    enum: tuple[str, ...] | None = None,
    description: str = "",
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    if enum is not None:
        schema["enum"] = list(enum)
    if default is not None:
        schema["default"] = default
    param: dict[str, Any] = {
        "name": name,
        "in": "query",
        "required": False,
        "schema": schema,
    }
    if description:
        param["description"] = description
    return param


def _q_str_array(name: str, *, description: str = "") -> dict[str, Any]:
    """Mảng chuỗi lặp lại ``?name=A&name=B`` (form/explode)."""
    param: dict[str, Any] = {
        "name": name,
        "in": "query",
        "required": False,
        "schema": {"type": "array", "items": {"type": "string"}},
        "style": "form",
        "explode": True,
    }
    if description:
        param["description"] = description
    return param


_SUMMARY_RANGE_ENUM = ("7", "14", "30", "all")

_TASKS_QUERY_PARAMS = [
    _q_int("page", default=1, description="Trang hiện tại (1-based)."),
    _q_int(
        "per_page",
        default=25,
        maximum=100,
        description="Số task mỗi trang (tối đa 100).",
    ),
    _q_str_array(
        "status",
        description="Lọc theo trạng thái, gửi lặp lại ?status=A&status=B.",
    ),
    _q_str("form_id", description="Lọc theo form."),
    _q_str("project_id", description="Lọc theo project."),
    _q_str("area_type", description="Lọc theo loại area."),
    _q_str("q", description="Tìm kiếm trong goal/task."),
]

_TRACE_QUERY_PARAMS = [
    _q_str("cursor", description="Con trỏ phân trang từ next_cursor."),
    _q_int("limit", default=50, maximum=200, description="Số sự kiện tối đa."),
]

_SUMMARY_QUERY_PARAMS = [
    _q_str(
        "days",
        default="all",
        enum=_SUMMARY_RANGE_ENUM,
        description="Khoảng thời gian: 7, 14, 30 hoặc all.",
    ),
    _q_str(
        "range",
        enum=_SUMMARY_RANGE_ENUM,
        description="Bí danh legacy của days khi thiếu days.",
    ),
]

_LEDGER_QUERY_PARAMS = [
    _q_str("task_id", description="Lọc theo task."),
    _q_str("resolver", description="Lọc theo người giải quyết."),
    _q_int("limit", default=50, maximum=500, description="Số dòng tối đa."),
]

_SETTINGS_QUERY_PARAMS = [
    _q_str(
        "tab",
        default="general",
        enum=("general", "mcp"),
        description="Tab cấu hình: general hoặc mcp.",
    ),
]


@contextmanager
def _engine(request: Request) -> Iterator[Engine]:
    """Mở engine theo từng yêu cầu; lỗi kết nối -> 503 fail-closed."""
    factory = request.app.state.engine_factory
    dsn = request.app.state.config.db_dsn
    engine: Engine | None = None
    try:
        engine = factory(dsn)
    except Exception as exc:  # noqa: BLE001 — phân loại rồi map 503/raise
        if is_db_connection_error(exc) or isinstance(
            exc, BoardDbUnavailableError
        ):
            raise BffHttpError(
                503,
                "db_unavailable",
                "central database is unreachable — fail closed, nothing read",
            ) from exc
        raise
    try:
        yield engine
    finally:
        try:
            engine.close()
        except Exception:  # noqa: BLE001 — đóng kết nối lỗi không che lỗi chính
            pass


def _human(request: Request) -> bv.CallerContext:
    return bv.human_caller(node_id=request.app.state.local_node_id)


def _query_dict(request: Request) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, value in request.query_params.multi_items():
        out.setdefault(key, []).append(value)
    return out


def _validation_error(field: str, message: str) -> BffHttpError:
    return BffHttpError(
        422,
        "validation_error",
        f"validation failed for {field}",
        {
            "fields": [
                {
                    "loc": ["query", field],
                    "msg": message,
                    "type": "value_error",
                }
            ]
        },
    )


def _parse_positive(
    query: dict[str, list[str]], field: str, *, default: int
) -> int:
    values = query.get(field)
    if not values:
        return default
    raw = values[0]
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise _validation_error(field, f"{field} must be an integer >= 1")
    if value < 1:
        raise _validation_error(field, f"{field} must be >= 1")
    return value


def _parse_limit(
    query: dict[str, list[str]],
    field: str,
    *,
    default: int,
    maximum: int,
) -> int:
    value = _parse_positive(query, field, default=default)
    return min(value, maximum)


def _summary_range(request: Request) -> tuple[str, int | None]:
    """``days=7|14|30|all`` (alias legacy ``range`` khi thiếu ``days``)."""
    query = _query_dict(request)
    field = "days"
    raw: str | None = None
    if "days" in query:
        raw = query["days"][0]
    elif "range" in query:
        field = "range"
        raw = query["range"][0]
    if raw is None:
        return "all", None
    if raw not in ("7", "14", "30", "all"):
        raise _validation_error(
            field, f"{field} must be one of 7, 14, 30, all"
        )
    return bv.parse_summary_range({"range": [raw]})


def _classify_unreadable(
    engine: Engine,
    task_id: str,
    artifact_id: int,
    ref: str,
    node_id: str | None,
    fallback_message: str | None,
) -> str:
    """Phân loại ``unreadable`` của Phase 1 theo hợp đồng §3 (Fn-Artifact).

    Thứ tự kiểm tra cố định (G6): (1) thoát khỏi repo đã đăng ký,
    (2) node khác giữ vị trí (chọn xác định ORDER BY node_id LIMIT 1),
    (3) thiếu cục bộ — giữ nguyên thông điệp Phase 1.
    """
    row = engine.fetchone(
        """SELECT t.project_id, a.content_ref
           FROM artifacts a JOIN tasks t ON t.task_id = a.task_id
           WHERE a.artifact_id = %s AND a.task_id = %s""",
        (artifact_id, task_id),
    )
    ref_text = (
        str(row.get("content_ref") or "") if row is not None else (ref or "")
    )
    project_id = (
        str(row.get("project_id") or "") if row is not None else ""
    )

    local_repo: Path | None = None
    if node_id and project_id:
        location = engine.fetchone(
            "SELECT repo FROM project_locations "
            "WHERE project_id = %s AND node_id = %s",
            (project_id, node_id),
        )
        if location and location.get("repo"):
            local_repo = Path(str(location["repo"])).resolve()

    if ref_text:
        ref_path = Path(ref_text)
        if ref_path.is_absolute():
            return "artifact body path escapes the registered repo"
        if local_repo is not None:
            try:
                candidate = (local_repo / ref_text).resolve()
                candidate.relative_to(local_repo)
            except (ValueError, OSError):
                return "artifact body path escapes the registered repo"

    if project_id:
        other = engine.fetchone(
            """SELECT node_id FROM project_locations
               WHERE project_id = %s AND node_id IS NOT NULL
                 AND node_id <> %s
               ORDER BY node_id LIMIT 1""",
            (project_id, node_id or ""),
        )
        if other and other.get("node_id"):
            return f"artifact body is on node {other['node_id']}"

    return (
        fallback_message
        or "The artifact content is not a readable file in this node's repo"
    )


@router.get(
    "/bootstrap",
    response_model=schemas.BootstrapResponse,
    operation_id="bootstrap",
)
def bootstrap(request: Request, response: Response) -> schemas.BootstrapResponse:
    caller = _human(request)
    config = request.app.state.config
    node_id = request.app.state.local_node_id
    with _engine(request) as engine:
        general = bv.build_general_info(engine, caller, config)
        reg = bv.build_registration_options(engine, caller, node_id)
        pause = bv.build_node_pause(engine, caller, node_id)
    app_version = str(general.node_version)
    db_version = general.db_version
    token = request.app.state.csrf_token
    response.headers.append(
        "set-cookie",
        f"board_csrf={token}; Path=/; SameSite=Strict; HttpOnly",
    )
    return schemas.BootstrapResponse(
        server_time=int(request.app.state.clock()),
        node=schemas.BootstrapNode(
            node_id=node_id,
            registered=reg.node_registered,
            paused=pause.paused,
        ),
        versions=schemas.BootstrapVersions(
            app=app_version,
            db=db_version,
            mismatch=(
                db_version is not None and str(app_version) != str(db_version)
            ),
        ),
        capabilities=schemas.BootstrapCapabilities(
            tracks=False,
            shared_artifacts=False,
            # Phase 3: kênh SSE /api/board/v1/events đã có (hợp đồng §5).
            sse=True,
        ),
        csrf_token=token,
    )


@router.get(
    "/dashboard",
    response_model=schemas.DashboardResponse,
    operation_id="get_dashboard",
)
def dashboard(request: Request) -> schemas.DashboardResponse:
    caller = _human(request)
    node_id = request.app.state.local_node_id
    with _engine(request) as engine:
        strip = bv.build_status_strip(engine, caller)
        pause = bv.build_node_pause(engine, caller, node_id)
        warnings = bv.build_migration_warnings(engine, caller)
        workers = [
            bv.WorkerView(
                agent_id=row["agent_id"],
                task_id=row.get("task_id"),
                last_heartbeat=row.get("last_heartbeat"),
                area_id=None,
                live=True,
            )
            for row in bv.living_workers(engine, caller)
        ]
    payload = {
        "strip": strip.to_dict(),
        "node_pause": pause.to_dict(),
        "warnings": [warning.to_dict() for warning in warnings],
        "living_workers": [worker.to_dict() for worker in workers],
    }
    return schemas.DashboardResponse.model_validate(epochify(payload))


@router.get(
    "/tasks",
    response_model=schemas.TaskListResponse,
    operation_id="list_tasks",
    openapi_extra={"parameters": _TASKS_QUERY_PARAMS},
)
def list_tasks(request: Request) -> schemas.TaskListResponse:
    caller = _human(request)
    query = _query_dict(request)
    page = _parse_positive(query, "page", default=1)
    per_page = min(_parse_positive(query, "per_page", default=25), 100)
    filters = bv.TaskListFilters.from_query(query)
    filters.page = page
    filters.per_page = per_page
    with _engine(request) as engine:
        result = bv.build_task_list(engine, caller, filters)
    return schemas.TaskListResponse.model_validate(epochify(result.to_dict()))


@router.get(
    "/tasks/{task_id}",
    response_model=schemas.TaskDetailResponse,
    operation_id="get_task",
)
def get_task(task_id: str, request: Request) -> schemas.TaskDetailResponse:
    caller = _human(request)
    with _engine(request) as engine:
        detail = bv.build_task_detail(
            engine, caller, task_id, node_id=request.app.state.local_node_id
        )
    return schemas.TaskDetailResponse.model_validate(epochify(detail.to_dict()))


@router.get(
    "/tasks/{task_id}/trace",
    response_model=schemas.TraceResponse,
    operation_id="get_task_trace",
    openapi_extra={"parameters": _TRACE_QUERY_PARAMS},
)
def get_task_trace(task_id: str, request: Request) -> schemas.TraceResponse:
    caller = _human(request)
    query = _query_dict(request)
    cursor = (query.get("cursor") or [None])[0] or None
    limit = _parse_limit(query, "limit", default=50, maximum=200)
    with _engine(request) as engine:
        trace = bv.build_task_trace(
            engine, caller, task_id, cursor=cursor, limit=limit
        )
    return schemas.TraceResponse.model_validate(epochify(trace.to_dict()))


@router.get(
    "/tasks/{task_id}/artifacts/{artifact_id}/content",
    response_model=schemas.ArtifactContentResponse,
    operation_id="get_artifact_content",
)
def get_artifact_content(
    task_id: str, artifact_id: int, request: Request
) -> schemas.ArtifactContentResponse:
    caller = _human(request)
    node_id = request.app.state.local_node_id
    with _engine(request) as engine:
        content = bv.build_artifact_content(
            engine, caller, task_id, artifact_id, node_id=node_id
        )
        if content.status == 404 or content.mode == "missing":
            raise BffHttpError(
                404, "not_found", content.message or "No such artifact."
            )
        if content.mode == "unreadable":
            message = _classify_unreadable(
                engine,
                task_id,
                artifact_id,
                content.content_ref or "",
                node_id,
                content.message,
            )
            raise BffHttpError(409, "refused", message)
    payload = {
        "artifact_id": content.artifact_id,
        "name": content.name,
        "kind": content.kind,
        "area_id": content.area_id,
        "phase": content.phase,
        "content_ref": content.content_ref,
        "markdown": content.markdown_text,
        "mode": content.mode,
        "items": content.items,
        "content_ref_display": content.content_ref_display,
        "inline_length": content.inline_length,
        "message": content.message,
        "task_id": content.task_id,
    }
    return schemas.ArtifactContentResponse.model_validate(epochify(payload))


@router.get(
    "/gates/pending",
    response_model=schemas.GatesResponse,
    operation_id="get_pending_gates",
)
def get_pending_gates(request: Request) -> schemas.GatesResponse:
    with _engine(request) as engine:
        gates = bv.build_gates(engine, _human(request))
    return schemas.GatesResponse.model_validate(epochify(gates.to_dict()))


@router.get(
    "/summary",
    response_model=schemas.SummaryResponse,
    operation_id="get_summary",
    openapi_extra={"parameters": _SUMMARY_QUERY_PARAMS},
)
def get_summary(request: Request) -> schemas.SummaryResponse:
    caller = _human(request)
    _label, days = _summary_range(request)
    with _engine(request) as engine:
        summary = bv.build_summary(engine, caller, days)
    return schemas.SummaryResponse.model_validate(epochify(summary.to_dict()))


@router.get(
    "/summary.csv",
    response_class=Response,
    operation_id="get_summary_csv",
    openapi_extra={"parameters": _SUMMARY_QUERY_PARAMS},
    responses={
        200: {
            "description": "Summary CSV export",
            "content": {
                "text/csv": {"schema": {"type": "string"}}
            },
        }
    },
)
def get_summary_csv(request: Request) -> Response:
    caller = _human(request)
    _label, days = _summary_range(request)
    with _engine(request) as engine:
        text = bv.build_summary_csv(engine, caller, days=days)
    return Response(content=text, media_type="text/csv; charset=utf-8")


@router.get(
    "/ledger",
    response_model=schemas.LedgerResponse,
    operation_id="get_ledger",
    openapi_extra={"parameters": _LEDGER_QUERY_PARAMS},
)
def get_ledger(request: Request) -> schemas.LedgerResponse:
    caller = _human(request)
    query = _query_dict(request)
    task_id = (query.get("task_id") or [None])[0] or None
    resolver = (query.get("resolver") or [None])[0] or None
    limit = _parse_limit(query, "limit", default=50, maximum=500)
    with _engine(request) as engine:
        ledger = bv.build_ledger(
            engine, caller, task_id=task_id, resolver=resolver, limit=limit
        )
    return schemas.LedgerResponse.model_validate(epochify(ledger.to_dict()))


@router.get(
    "/control-summary",
    response_model=schemas.ControlSummaryResponse,
    operation_id="get_control_summary",
)
def get_control_summary(request: Request) -> schemas.ControlSummaryResponse:
    with _engine(request) as engine:
        control = bv.build_control_summary(engine, _human(request))
    return schemas.ControlSummaryResponse.model_validate(
        epochify(control.to_dict())
    )


def _paused_nodes(engine: Engine) -> list[dict[str, Any]]:
    """Đọc sức khỏe node đang pause (Fn-Status: truy vấn đọc giới hạn)."""
    try:
        rows = engine.fetchall(
            "SELECT node_id, paused_at, paused_by FROM nodes "
            "WHERE paused ORDER BY node_id"
        )
    except Exception as exc:  # noqa: BLE001 — pre-0024: chưa có pause
        if is_db_connection_error(exc):
            raise BoardDbUnavailableError(str(exc)) from exc
        return []
    return [
        {
            "node_id": str(row["node_id"]),
            "paused_at": to_epoch(row.get("paused_at")),
            "paused_by": row.get("paused_by"),
        }
        for row in rows
    ]


@router.get(
    "/status",
    response_model=schemas.StatusResponse,
    operation_id="get_status",
)
def get_status(request: Request) -> schemas.StatusResponse:
    caller = _human(request)
    config = request.app.state.config
    node_id = request.app.state.local_node_id
    with _engine(request) as engine:
        status = bv.build_status(engine, caller)
        general = bv.build_general_info(engine, caller, config)
        reg = bv.build_registration_options(engine, caller, node_id)
        pause = bv.build_node_pause(engine, caller, node_id)
        paused_nodes = _paused_nodes(engine)
    app_version = str(general.node_version)
    db_version = general.db_version
    payload = {
        "db_reachable": True,
        "versions": {
            "app": app_version,
            "db": db_version,
            "mismatch": (
                db_version is not None and str(app_version) != str(db_version)
            ),
        },
        "node": {
            "node_id": node_id,
            "registered": reg.node_registered,
            "paused": pause.paused,
        },
        "paused_nodes": paused_nodes,
        "queue": {
            "pending_notices": status.pending_notices,
            "held_decisions": status.held_decisions,
            "held_inbox": status.held_inbox,
            "spawn_alerts": [alert.to_dict() for alert in status.spawn_alerts],
        },
        "by_status": status.by_status,
        "agents_by_role": status.agents_by_role,
    }
    return schemas.StatusResponse.model_validate(epochify(payload))


@router.get(
    "/projects",
    response_model=schemas.ProjectsResponse,
    operation_id="get_projects",
)
def get_projects(request: Request) -> schemas.ProjectsResponse:
    caller = _human(request)
    node_id = request.app.state.local_node_id
    with _engine(request) as engine:
        projects = bv.build_projects(engine, caller, node_id)
    return schemas.ProjectsResponse.model_validate(epochify(projects.to_dict()))


@router.get(
    "/projects/registration-options",
    response_model=schemas.RegistrationOptions,
    operation_id="get_registration_options",
)
def get_registration_options(request: Request) -> schemas.RegistrationOptions:
    caller = _human(request)
    node_id = request.app.state.local_node_id
    with _engine(request) as engine:
        options = bv.build_registration_options(engine, caller, node_id)
    return schemas.RegistrationOptions.model_validate(epochify(options.to_dict()))


@router.get(
    "/settings",
    response_model=schemas.SettingsResponse,
    operation_id="get_settings",
    openapi_extra={"parameters": _SETTINGS_QUERY_PARAMS},
)
def get_settings(request: Request) -> schemas.SettingsResponse:
    caller = _human(request)
    config = request.app.state.config
    query = _query_dict(request)
    tab = (query.get("tab") or ["general"])[0] or "general"
    with _engine(request) as engine:
        settings = bv.build_settings(engine, caller, config, tab)
    return schemas.SettingsResponse.model_validate(epochify(settings.to_dict()))


@router.get(
    "/helpers",
    response_model=schemas.HelpersResponse,
    operation_id="get_helpers",
)
def get_helpers(request: Request) -> schemas.HelpersResponse:
    caller = _human(request)
    node_id = request.app.state.local_node_id
    with _engine(request) as engine:
        helpers = bv.build_helpers(engine, caller, node_id)
    return schemas.HelpersResponse.model_validate(epochify(helpers.to_dict()))


@router.get(
    "/pending-area",
    response_model=schemas.PendingAreaResponse,
    operation_id="get_pending_area",
)
def get_pending_area(request: Request) -> schemas.PendingAreaResponse:
    with _engine(request) as engine:
        pending = bv.build_pending_area(engine, _human(request))
    return schemas.PendingAreaResponse.model_validate(epochify(pending.to_dict()))


@router.get(
    "/events",
    response_class=StreamingResponse,
    operation_id="get_events",
    responses={
        200: {
            "description": "board.invalidate SSE stream",
            "content": {
                "text/event-stream": {"schema": {"type": "string"}}
            },
        }
    },
)
async def get_events(request: Request) -> StreamingResponse:
    """Kênh SSE chỉ đọc: snapshot đầu trước byte đầu, lỗi DB -> 503 JSON."""
    factory = request.app.state.engine_factory
    dsn = request.app.state.config.db_dsn
    try:
        snapshot = await asyncio.to_thread(sse.open_snapshot, factory, dsn)
    except Exception as exc:  # noqa: BLE001 — phân loại rồi map 503/raise
        if is_db_connection_error(exc) or isinstance(
            exc, BoardDbUnavailableError
        ):
            raise BffHttpError(
                503,
                "db_unavailable",
                "central database is unreachable — fail closed, nothing read",
            ) from exc
        raise
    state = request.app.state
    stream = sse.event_stream(
        factory,
        dsn,
        snapshot,
        poll_seconds=state.sse_poll_seconds,
        heartbeat_seconds=state.sse_heartbeat_seconds,
        clock=state.clock,
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
