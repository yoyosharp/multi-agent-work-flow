"""App factory và entry serve cho Board BFF (FastAPI, chỉ đọc)."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from workflow_app.board_views.errors import (
    BoardAccessRefused,
    BoardCommandRefused,
    BoardDbUnavailableError,
    BoardNotFoundError,
    StaleSlotError,
    is_db_connection_error,
)
from workflow_app.board_views.queries import to_epoch
from workflow_app.board_views.settings import node_id_from_config
from workflow_app.bff.command_routes import command_router
from workflow_app.bff.errors import BffHttpError, error_body, new_request_id
from workflow_app.bff.idempotency import IdempotencyStore
from workflow_app.bff.routes import router
from workflow_app.bff.security import SecurityMiddleware
from workflow_app.bff.static import DEFAULT_STATIC_DIR, build_static_router
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch


def _request_id(request: Request) -> str:
    state = request.scope.get("state") or {}
    return str(state.get("bff_request_id") or new_request_id())


def _error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=error_body(
            code,
            message,
            details=details,
            request_id=_request_id(request),
        ),
    )


def create_app(
    config: Any = None,
    *,
    port: int | None = None,
    engine_factory: Callable[[str], Any] | None = None,
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost"),
    max_body_bytes: int = 262144,
    csrf_token: str | None = None,
    clock: Callable[[], int] = now_epoch,
    static_dir: Path | str | None = None,
    sse_poll_seconds: float = 3.0,
    sse_heartbeat_seconds: float = 25.0,
) -> FastAPI:
    """Tạo app FastAPI độc lập; node_id cục bộ giải một lần trên app.state."""
    cfg = config or load_config()
    listen_port = int(port if port is not None else cfg.board_port)
    app = FastAPI(
        title="Board BFF",
        version="1",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.config = cfg
    app.state.port = listen_port
    app.state.local_node_id = node_id_from_config(cfg)
    app.state.engine_factory = engine_factory or connect
    app.state.csrf_token = csrf_token or secrets.token_urlsafe(32)
    app.state.idempotency = IdempotencyStore()
    app.state.clock = clock
    app.state.sse_poll_seconds = float(sse_poll_seconds)
    app.state.sse_heartbeat_seconds = float(sse_heartbeat_seconds)
    app.add_middleware(
        SecurityMiddleware,
        allowed_hosts=tuple(allowed_hosts),
        port=listen_port,
        max_body_bytes=int(max_body_bytes),
    )

    @app.exception_handler(BffHttpError)
    async def _bff_http(request: Request, exc: BffHttpError) -> JSONResponse:
        return _error_response(
            request, exc.status_code, exc.code, exc.message, exc.details
        )

    @app.exception_handler(StaleSlotError)
    async def _stale(request: Request, exc: StaleSlotError) -> JSONResponse:
        details = dict(exc.details)
        details["updated_at"] = to_epoch(details.get("updated_at"))
        return _error_response(request, 409, "stale_slot", str(exc), details)

    @app.exception_handler(BoardNotFoundError)
    async def _not_found(
        request: Request, exc: BoardNotFoundError
    ) -> JSONResponse:
        return _error_response(request, 404, "not_found", str(exc))

    @app.exception_handler(BoardAccessRefused)
    async def _access_refused(
        request: Request, exc: BoardAccessRefused
    ) -> JSONResponse:
        return _error_response(request, 409, "refused", str(exc))

    @app.exception_handler(BoardCommandRefused)
    async def _command_refused(
        request: Request, exc: BoardCommandRefused
    ) -> JSONResponse:
        return _error_response(request, 409, "refused", str(exc))

    @app.exception_handler(BoardDbUnavailableError)
    async def _db_unavailable(
        request: Request, exc: BoardDbUnavailableError
    ) -> JSONResponse:
        return _error_response(request, 503, "db_unavailable", str(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields = []
        for err in exc.errors():
            loc = [str(part) for part in (err.get("loc") or ())]
            fields.append(
                {
                    "loc": loc,
                    "msg": str(err.get("msg") or "invalid"),
                    "type": str(err.get("type") or "value_error"),
                }
            )
        return _error_response(
            request,
            422,
            "validation_error",
            "request validation failed",
            {"fields": fields},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        status_code = int(exc.status_code)
        detail = str(exc.detail or "http error")
        if status_code == 404:
            return _error_response(request, 404, "not_found", detail)
        if 400 <= status_code < 500:
            return _error_response(request, status_code, "bad_request", detail)
        return _error_response(request, status_code, "internal_error", detail)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        if is_db_connection_error(exc):
            return _error_response(request, 503, "db_unavailable", str(exc))
        return _error_response(
            request, 500, "internal_error", "internal server error"
        )

    app.include_router(router)
    app.include_router(command_router)
    resolved_static = (
        Path(static_dir) if static_dir is not None else DEFAULT_STATIC_DIR
    )
    static_router = build_static_router(resolved_static)
    if static_router is not None:
        app.include_router(static_router)
    return app


def serve_bff(config: Any = None, port: int | None = None) -> None:
    """Chạy BFF standalone: uvicorn một worker, chỉ 127.0.0.1."""
    import uvicorn

    cfg = config or load_config()
    board_host = str(getattr(cfg, "board_host", "127.0.0.1") or "127.0.0.1")
    if board_host not in ("127.0.0.1", "localhost"):
        raise ValueError(
            f"bff refuses to bind a non-loopback host: {board_host!r}"
        )
    listen_port = int(port if port is not None else cfg.board_port)
    app = create_app(cfg, port=listen_port)
    uvicorn.run(app, host="127.0.0.1", port=listen_port, log_level="info")
