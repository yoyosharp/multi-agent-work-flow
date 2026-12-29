"""Projects, areas, registration options, guard install, and helpers."""

from __future__ import annotations

from typing import Any

from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.dto import (
    ALL_STATUSES,
    IMPLICIT_AREA_TYPE,
    GuardInstallView,
    HelperBindingView,
    HelpersView,
    ProjectAreaView,
    ProjectView,
    ProjectsView,
    RegistrationOptionsView,
    implicit_area,
)
from workflow_app.board_views.errors import db_guard, is_db_connection_error
from workflow_app.board_views.queries import to_epoch
from workflow_app.db import Engine


def _project_views(engine: Engine, node_id: str | None) -> list[ProjectView]:
    from workflow_app.bootstrap import guard_hook_installed

    projects = engine.fetchall(
        """SELECT p.project_id, p.name, p.workflow_version,
                  pl.repo, pl.harness
           FROM projects p
           LEFT JOIN project_locations pl
             ON pl.project_id = p.project_id AND pl.node_id = %s
           ORDER BY p.project_id""",
        (node_id,),
    )
    out: list[ProjectView] = []
    for project in projects:
        pid = str(project["project_id"])
        counts = {
            row["status"]: int(row["n"])
            for row in engine.fetchall(
                "SELECT status, COUNT(*) AS n FROM tasks "
                "WHERE project_id = %s GROUP BY status",
                (pid,),
            )
        }
        counts_text = (
            ", ".join(
                f"{status}: {counts[status]}"
                for status in ALL_STATUSES
                if status in counts
            )
            or "no tasks"
        )
        pending = engine.fetchone(
            """SELECT COUNT(*) AS n FROM decisions d
               JOIN tasks t ON t.task_id = d.task_id
               WHERE t.project_id = %s AND d.status = 'HELD'""",
            (pid,),
        )
        last = engine.fetchone(
            "SELECT MAX(last_action_at) AS last_action FROM tasks "
            "WHERE project_id = %s",
            (pid,),
        )
        repo = project.get("repo")
        harness = project.get("harness")
        if not repo:
            on_this_node = False
            guard = None
            guard_status = "not on this node"
            location_text = "not on this node"
        else:
            on_this_node = True
            try:
                guard = bool(
                    harness and guard_hook_installed(harness, repo)
                )
            except OSError:
                guard = False
            guard_status = "installed" if guard else "not installed"
            location_text = str(repo)
        area_id = implicit_area(pid)
        area = ProjectAreaView(
            area_id=area_id,
            area_type=IMPLICIT_AREA_TYPE,
            project_id=pid,
            name=project.get("name"),
            repo=repo,
            harness=harness,
            on_this_node=on_this_node,
            guard_hook_installed=guard,
            guard_status=guard_status,
            location_text=location_text,
        )
        out.append(
            ProjectView(
                project_id=pid,
                name=project.get("name"),
                workflow_version=project.get("workflow_version"),
                area_id=area_id,
                area_type=IMPLICIT_AREA_TYPE,
                repo=repo,
                harness=harness,
                on_this_node=on_this_node,
                guard_hook_installed=guard,
                guard_status=guard_status,
                location_text=location_text,
                counts=counts,
                counts_text=counts_text,
                pending_gates=int(pending["n"]) if pending else 0,
                last_activity=(
                    last.get("last_action") if last is not None else None
                ),
                areas=[area],
            )
        )
    return out


def _registration_options(
    engine: Engine,
    node_id: str | None,
    projects: list[ProjectView] | None = None,
) -> RegistrationOptionsView:
    node_registered = False
    if node_id:
        try:
            row = engine.fetchone(
                "SELECT 1 AS ok FROM nodes WHERE node_id = %s", (node_id,)
            )
            node_registered = row is not None
        except Exception as exc:  # noqa: BLE001 — optional node row lookup
            if is_db_connection_error(exc):
                raise
    return RegistrationOptionsView(
        node_id=node_id,
        node_registered=node_registered,
        area_types=[IMPLICIT_AREA_TYPE],
        harnesses=["claude", "codex"],
        projects=list(projects or []),
    )


def _helpers_view(engine: Engine, node_id: str | None) -> HelpersView:
    from workflow_app.roles import list_helper_bindings

    rows = list_helper_bindings(engine)
    bindings = [
        HelperBindingView(
            agent_id=row.get("agent_id"),
            pid=row.get("pid"),
            harness=row.get("harness"),
            project_id=row.get("project_id"),
            bound_by=row.get("bound_by"),
            live=bool(row.get("live")),
            role=str(row.get("role") or "helper"),
            node_id=row.get("node_id"),
        )
        for row in rows
    ]
    projects = [
        dict(row)
        for row in engine.fetchall(
            "SELECT project_id, name FROM projects ORDER BY project_id"
        )
    ]
    return HelpersView(bindings=bindings, projects=projects, node_id=node_id)


def build_projects(
    engine: Engine,
    caller: CallerContext,
    node_id: str | None = None,
) -> ProjectsView:
    require_human(caller)
    node_id = node_id or caller.node_id
    with db_guard():
        projects = _project_views(engine, node_id)
        options = _registration_options(engine, node_id, projects)
        helpers = _helpers_view(engine, node_id)
        return ProjectsView(
            node_id=node_id,
            projects=projects,
            registration_options=options,
            helpers=helpers,
        )


def build_registration_options(
    engine: Engine,
    caller: CallerContext,
    node_id: str | None = None,
) -> RegistrationOptionsView:
    require_human(caller)
    node_id = node_id or caller.node_id
    with db_guard():
        projects = _project_views(engine, node_id)
        return _registration_options(engine, node_id, projects)


def build_helpers(
    engine: Engine,
    caller: CallerContext,
    node_id: str | None = None,
) -> HelpersView:
    require_human(caller)
    node_id = node_id or caller.node_id
    with db_guard():
        return _helpers_view(engine, node_id)


def build_guard_install(
    engine: Engine,
    caller: CallerContext,
    node_id: str | None = None,
) -> GuardInstallView:
    require_human(caller)
    node_id = node_id or caller.node_id
    with db_guard():
        return GuardInstallView(
            node_id=node_id,
            projects=_project_views(engine, node_id),
            harnesses=["claude", "codex"],
        )


__all__ = [
    "build_guard_install",
    "build_helpers",
    "build_projects",
    "build_registration_options",
]
