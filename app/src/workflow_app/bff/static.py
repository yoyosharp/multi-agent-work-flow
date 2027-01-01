"""Phục vụ bản build FE tĩnh cùng origin từ BFF (Phase 3).

Thư mục mặc định ``app/src/workflow_app/bff/static`` (separation-plan §7 #2:
bản build commit vì đường cài đặt tree/editable không chạy npm). Catch-all
đăng ký SAU cùng, bỏ qua ``api``, ``api/*``, ``events`` để không bao giờ che
route JSON; file thật trong static -> trả file (kiểm tra containment), còn
lại -> ``index.html`` cho SPA fallback. Chỉ GET/HEAD.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from workflow_app.bff.errors import error_body, new_request_id

DEFAULT_STATIC_DIR = Path(__file__).resolve().parent / "static"

_RESERVED_PREFIXES = ("api", "events")


def _is_reserved(full_path: str) -> bool:
    cleaned = full_path.strip("/")
    if not cleaned:
        return False
    first = cleaned.split("/", 1)[0]
    return first in _RESERVED_PREFIXES


def _not_found(request: Request) -> JSONResponse:
    state = request.scope.get("state") or {}
    request_id = str(state.get("bff_request_id") or new_request_id())
    return JSONResponse(
        status_code=404,
        content=error_body("not_found", "not found", request_id=request_id),
    )


def _resolve_inside(static_dir: Path, relative: str) -> Path | None:
    """Đường dẫn file thật nằm trong static_dir; thoát ra ngoài -> None."""
    if not relative:
        return None
    try:
        root = static_dir.resolve()
        candidate = (root / relative).resolve()
        candidate.relative_to(root)
    except (ValueError, OSError):
        return None
    if candidate.is_dir() or not candidate.is_file():
        return None
    return candidate


def _content_type(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed:
        return guessed
    if path.suffix == ".js":
        return "text/javascript"
    return "application/octet-stream"


def build_static_router(static_dir: Path) -> APIRouter | None:
    """Router catch-all cho SPA; None nếu thư mục static không tồn tại."""
    if not static_dir.is_dir():
        return None
    index_path = static_dir / "index.html"
    router = APIRouter(include_in_schema=False)

    @router.get("/{full_path:path}")
    def serve_spa(full_path: str, request: Request) -> Response:
        if _is_reserved(full_path):
            return _not_found(request)
        target = _resolve_inside(static_dir, full_path)
        if target is not None:
            cache = (
                "public, max-age=31536000, immutable"
                if target.parent == (static_dir.resolve() / "assets")
                else "no-cache"
            )
            return FileResponse(
                target,
                media_type=_content_type(target),
                headers={"Cache-Control": cache},
            )
        if index_path.is_file():
            return FileResponse(
                index_path,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )
        return _not_found(request)

    return router
