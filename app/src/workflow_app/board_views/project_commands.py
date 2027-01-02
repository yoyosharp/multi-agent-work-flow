"""Lệnh ghi project / settings / helper cho Board (Phase 5, contract §4).

Framework-free: chỉ stdlib + các module workflow_app không kéo web
framework. Mỗi lệnh nhận ``CallerContext`` (chỉ human), tự suy node từ
``caller.node_id`` (server đặt, không bao giờ đọc từ thân yêu cầu), giữ
nguyên văn thông điệp từ chối của service và chỉ ánh xạ lỗi kết nối DB
sang ``BoardDbUnavailableError``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.dto import (
    IMPLICIT_AREA_TYPE,
    GuardInstallInput,
    GuardInstallResult,
    HelperBindInput,
    HelperBindResult,
    HelperUnbindInput,
    HelperUnbindResult,
    McpRegisterInput,
    McpRegisterResult,
    ProjectAreaView,
    ProjectRegisterInput,
    ProjectRegisterResult,
    implicit_area,
)
from workflow_app.board_views.errors import (
    BoardCommandRefused,
    BoardViewError,
    is_db_connection_error,
)
from workflow_app.db import Engine, use_actor

_NODE_NOT_REGISTERED_MARKER = "no node_id on this node"


def _map_command_error(exc: Exception) -> None:
    """Re-raise domain/DB errors in their typed board form."""
    if isinstance(exc, BoardViewError):
        raise exc
    if is_db_connection_error(exc):
        from workflow_app.board_views.errors import BoardDbUnavailableError

        raise BoardDbUnavailableError(str(exc)) from exc
    try:
        from workflow_app.roles import RoleError
    except Exception:  # noqa: BLE001
        RoleError = ()  # type: ignore[assignment,misc]
    if isinstance(exc, (RoleError, ValueError)):
        raise BoardCommandRefused(str(exc)) from exc
    raise exc


def _require_node(engine: Engine, node_id: str | None) -> str:
    """Node id do server đặt; thiếu node_id file → 409 ``node_not_registered``."""
    if not node_id:
        raise BoardCommandRefused(
            "no node_id on this node — run `workflow-app install` first"
        )
    row = engine.fetchone(
        "SELECT 1 AS ok FROM nodes WHERE node_id = %s", (node_id,)
    )
    if row is None:
        raise BoardCommandRefused(
            f"node {node_id!r} is not registered in the DB — "
            "run workflow-app install first"
        )
    return node_id


def ensure_project_on_node(
    engine: Engine,
    caller: CallerContext,
    project_id: str,
    node_id: str | None,
) -> dict[str, Any]:
    """Bảo đảm project có location trên node cục bộ; trả row location.

    Helper mới của Phase 5 (dùng chung cho bind và guard) — kiểm tra
    ``project_locations`` theo (project_id, node_id)."""
    require_human(caller)
    if not node_id:
        raise BoardCommandRefused(
            "no node_id on this node — run `workflow-app install` first"
        )
    row = engine.fetchone(
        """SELECT project_id, node_id, repo, harness
           FROM project_locations
           WHERE project_id = %s AND node_id = %s""",
        (project_id, node_id),
    )
    if row is None:
        raise BoardCommandRefused(
            f"project {project_id!r} is not registered on this node"
        )
    return dict(row)


def _guard_hook_installed(harness: str, repo: str) -> bool:
    from workflow_app.bootstrap import guard_hook_installed

    try:
        return bool(guard_hook_installed(harness, repo))
    except OSError:
        return False


def register_project(
    engine: Engine, caller: CallerContext, payload: ProjectRegisterInput
) -> ProjectRegisterResult:
    """Đăng ký project trên node này — cùng logic ``cli.cmd_init``.

    Phần DB (project row + seed config + location row) nằm trong một
    transaction; ``install_static_resources`` ghi file sau khi commit
    (non-transactional carve-out: file-side, không rollback DB; lỗi được
    báo honest kèm phần đã ghi)."""
    require_human(caller)
    use_actor("human")
    try:
        node_id = _require_node(engine, payload.node_id or caller.node_id)
        from workflow_app.bootstrap import HARNESSES, install_static_resources
        from workflow_app.config import load_config
        from workflow_app.db import now_epoch
        from workflow_app.project_registry import create_project_row

        project_id = str(payload.project_id or "").strip()
        if not project_id:
            raise BoardCommandRefused("project_id is required")
        areas = list(payload.areas or [])
        if len(areas) != 1:
            raise BoardCommandRefused(
                f"pre-7.1: exactly one backend area is required (got {len(areas)})"
            )
        area = areas[0]
        area_type = str(area.area_type or "").strip()
        if area_type != IMPLICIT_AREA_TYPE:
            raise BoardCommandRefused(
                f"pre-7.1: only the backend area is supported (got {area_type!r})"
            )
        harness = str(area.harness or "").strip()
        if harness not in HARNESSES:
            raise BoardCommandRefused(
                f"unknown harness {harness!r} (only claude and codex)"
            )
        raw_path = str(area.path or "").strip()
        repo = Path(raw_path).resolve() if raw_path else None
        if repo is None or not repo.is_dir():
            raise BoardCommandRefused(
                f"project directory {str(repo)!r} does not exist"
            )
        existing = engine.fetchone(
            """SELECT 1 AS ok FROM project_locations
               WHERE project_id = %s AND node_id = %s""",
            (project_id, node_id),
        )
        if existing is not None:
            raise BoardCommandRefused(
                f"project {project_id!r} is already registered on this "
                "node — refusing"
            )
        has_history = (repo / ".history").is_dir()
        workflow_version = None if has_history else load_config().app_version
        name = (payload.name or "").strip() or project_id
        with engine.transaction():
            create_project_row(engine, project_id, name, workflow_version)
            engine.execute(
                """INSERT INTO project_locations
                       (project_id, node_id, repo, harness, created_at)
                   VALUES (%s, %s, %s, %s, %s)""",
                (project_id, node_id, str(repo), harness, now_epoch()),
            )
        try:
            install_static_resources(harness, str(repo))
        except (OSError, ValueError) as exc:
            raise BoardCommandRefused(
                f"project {project_id!r} recorded on this node, but static "
                f"install failed: {exc}"
            ) from exc
        guard = _guard_hook_installed(harness, str(repo))
        area_view = ProjectAreaView(
            area_id=implicit_area(project_id),
            area_type=IMPLICIT_AREA_TYPE,
            project_id=project_id,
            name=name,
            repo=str(repo),
            harness=harness,
            on_this_node=True,
            guard_hook_installed=guard,
            guard_status="installed" if guard else "not installed",
            location_text=str(repo),
        )
        return ProjectRegisterResult(project_id=project_id, areas=[area_view])
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover


def guard_install(
    engine: Engine, caller: CallerContext, payload: GuardInstallInput
) -> GuardInstallResult:
    """Cài hooks/guard cho đúng project/area trên node này — không bao giờ
    đụng config global (không gọi ``register_mcp_global``)."""
    require_human(caller)
    use_actor("human")
    try:
        node_id = _require_node(engine, payload.node_id or caller.node_id)
        from workflow_app.bootstrap import HARNESSES, install_static_resources

        project_id = str(payload.project_id or "").strip()
        harness = str(payload.harness or "").strip()
        if harness not in HARNESSES:
            raise BoardCommandRefused(
                f"unknown harness {harness!r} (only claude and codex)"
            )
        area_id = str(payload.area_id or "").strip()
        if area_id != implicit_area(project_id):
            raise BoardCommandRefused(
                f"area {area_id!r} does not belong to project {project_id!r}"
            )
        row = engine.fetchone(
            """SELECT p.project_id, p.name, pl.repo
               FROM projects p
               LEFT JOIN project_locations pl
                 ON pl.project_id = p.project_id AND pl.node_id = %s
               WHERE p.project_id = %s""",
            (node_id, project_id),
        )
        if row is None:
            raise BoardCommandRefused(f"no such project: {project_id!r}")
        repo = str(row.get("repo") or "")
        if not repo:
            raise BoardCommandRefused(
                f"project {project_id!r} is not registered on this node"
            )
        if not Path(repo).is_dir():
            raise BoardCommandRefused(
                f"project {project_id!r} has no repo directory on this "
                f"machine (repo: {repo!r}) — record the repo for the project "
                "first, or install by hand"
            )
        try:
            installed = install_static_resources(harness, repo)
        except (OSError, ValueError) as exc:
            raise BoardCommandRefused(str(exc)) from exc
        return GuardInstallResult(installed=list(installed))
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover


def mcp_register(
    engine: Engine, caller: CallerContext, payload: McpRegisterInput
) -> McpRegisterResult:
    """Đăng ký MCP server global cho harness — không đụng project nào."""
    require_human(caller)
    use_actor("human")
    try:
        from workflow_app.bootstrap import HARNESSES, register_mcp_global

        harness = str(payload.harness or "").strip()
        if harness not in HARNESSES:
            raise BoardCommandRefused(
                f"unknown harness {harness!r} (only claude and codex)"
            )
        try:
            note = register_mcp_global(harness)
        except (OSError, ValueError) as exc:
            raise BoardCommandRefused(str(exc)) from exc
        return McpRegisterResult(harness=harness, note=note)
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover


def bind_helper_command(
    engine: Engine, caller: CallerContext, payload: HelperBindInput
) -> HelperBindResult:
    """Bind một session pid làm helper (chỉ human).

    Node luôn lấy từ ``caller.node_id`` (server đặt) — không bao giờ từ
    thân yêu cầu. Project phải đăng ký trên node này; sau đó uỷ quyền cho
    ``roles.bind_helper`` (kiểm tra OS + transaction riêng của nó)."""
    require_human(caller)
    use_actor("human")
    try:
        node_id = _require_node(engine, caller.node_id)
        ensure_project_on_node(engine, caller, payload.project_id, node_id)
        from workflow_app.board_views.commands import (
            bind_helper as _bind_helper,
        )

        return _bind_helper(
            engine,
            caller,
            HelperBindInput(
                pid=payload.pid,
                harness=payload.harness,
                project_id=payload.project_id,
                node_id=node_id,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover


def unbind_helper_command(
    engine: Engine, caller: CallerContext, payload: HelperUnbindInput
) -> HelperUnbindResult:
    """Gỡ helper binding theo pid (chỉ human); session quay về plane mặc định."""
    require_human(caller)
    use_actor("human")
    try:
        from workflow_app.board_views.commands import (
            unbind_helper as _unbind_helper,
        )

        return _unbind_helper(engine, caller, payload)
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover


__all__ = [
    "bind_helper_command",
    "ensure_project_on_node",
    "guard_install",
    "mcp_register",
    "register_project",
    "unbind_helper_command",
]
