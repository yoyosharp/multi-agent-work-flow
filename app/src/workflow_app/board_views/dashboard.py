"""Dashboard sections: status strip, gates, pending area, pause, ledger,
control summary, and status."""

from __future__ import annotations

from typing import Any

from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.dto import (
    IMPLICIT_AREA_TYPE,
    ControlSummaryEntry,
    ControlSummaryView,
    DashboardView,
    GateView,
    GatesView,
    LedgerRow,
    LedgerView,
    MigrationWarning,
    NodePauseAgentView,
    NodePauseView,
    PendingAreaView,
    PendingItemView,
    SpawnAlertView,
    StatusStripView,
    StatusView,
    WorkerView,
    implicit_area,
)
from workflow_app.board_views.errors import db_guard, is_db_connection_error
from workflow_app.board_views.queries import (
    living_workers,
    migration_warnings,
    stale_after_minutes,
)
from workflow_app.db import Engine, now_epoch, parse_json


def build_migration_warnings(
    engine: Engine, caller: CallerContext
) -> list[MigrationWarning]:
    require_human(caller)
    with db_guard():
        return migration_warnings(engine, caller)


def build_status_strip(engine: Engine, caller: CallerContext) -> StatusStripView:
    require_human(caller)
    with db_guard():
        workers = len(living_workers(engine, caller))
        stale_after = stale_after_minutes(engine, caller)
        plane = engine.fetchone(
            """SELECT COUNT(*) AS n FROM agents WHERE role = 'plane'
               AND last_heartbeat IS NOT NULL AND last_heartbeat > %s""",
            (now_epoch() - stale_after * 60,),
        )
        plane_online = bool(plane and plane["n"])
        gates = engine.fetchone(
            "SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD'"
        )
        review = engine.fetchone(
            "SELECT COUNT(*) AS n FROM tasks WHERE status IN "
            "('IN_REVIEW', 'WAITING_FOR_REVIEW')"
        )
        return StatusStripView(
            plane_online=plane_online,
            living_workers=workers,
            pending_gates=int(gates["n"]) if gates else 0,
            needs_review=int(review["n"]) if review else 0,
        )


def build_gates(
    engine: Engine,
    caller: CallerContext,
    task_id: str | None = None,
    limit: int | None = None,
) -> GatesView:
    require_human(caller)
    from workflow_app.human import pending_gates

    with db_guard():
        rows = pending_gates(engine, task_id=task_id, limit=limit)
        task_ids = list({str(row["task_id"]) for row in rows})
        projects: dict[str, str] = {}
        if task_ids:
            try:
                for row in engine.fetchall(
                    "SELECT task_id, project_id FROM tasks "
                    "WHERE task_id = ANY(%s)",
                    (task_ids,),
                ):
                    projects[str(row["task_id"])] = str(row.get("project_id") or "")
            except Exception as exc:  # noqa: BLE001 — optional enrichment
                if is_db_connection_error(exc):
                    raise
        gates: list[GateView] = []
        for row in rows:
            task = str(row.get("task_id") or "")
            project_id = projects.get(task)
            gates.append(
                GateView(
                    decision_id=int(row["decision_id"]),
                    task_id=task,
                    project_id=project_id,
                    area_id=implicit_area(project_id) if project_id else None,
                    area_type=IMPLICIT_AREA_TYPE,
                    gate=row.get("gate"),
                    verdict=row.get("verdict"),
                    decided_by=row.get("decided_by"),
                    status=row.get("status"),
                    expires_at=row.get("expires_at"),
                    created_at=row.get("created_at"),
                    task_status=row.get("task_status"),
                    task_phase=row.get("task_phase"),
                    task_goal=row.get("task_goal"),
                    form_id=row.get("form_id"),
                )
            )
        return GatesView(gates=gates)


def build_pending_area(engine: Engine, caller: CallerContext) -> PendingAreaView:
    require_human(caller)
    from workflow_app.pending import list_pending

    with db_guard():
        try:
            items = list_pending(engine)
        except Exception as exc:  # noqa: BLE001 — pre-0039: no pending area
            if is_db_connection_error(exc):
                raise
            return PendingAreaView(
                items=[], available=False, unavailable_reason=str(exc)
            )
        views: list[PendingItemView] = []
        for item in items:
            views.append(
                PendingItemView(
                    pending_id=int(item["pending_id"]),
                    state=str(item.get("state") or ""),
                    source=item.get("source"),
                    author=item.get("author"),
                    project_id=item.get("project_id"),
                    body=item.get("body"),
                    duplicate_of=item.get("duplicate_of"),
                    promoted_task_id=item.get("promoted_task_id"),
                    created_at=item.get("created_at"),
                    updated_at=item.get("updated_at"),
                    updated_by=item.get("updated_by"),
                )
            )
        return PendingAreaView(items=views)


def build_node_pause(
    engine: Engine,
    caller: CallerContext,
    node_id: str | None = None,
) -> NodePauseView:
    require_human(caller)
    node_id = node_id or caller.node_id
    if not node_id:
        return NodePauseView(
            node_id=None,
            mode="no_node",
            available=False,
            unavailable_reason=(
                "No node_id on this node — run workflow-app install first."
            ),
        )
    from workflow_app.pause import pause_status

    with db_guard():
        try:
            status = pause_status(engine, node_id)
        except Exception as exc:  # noqa: BLE001 — pre-0024: no pause yet
            if is_db_connection_error(exc):
                raise
            return NodePauseView(
                node_id=node_id,
                mode="unavailable",
                available=False,
                unavailable_reason=str(exc),
            )
        agents = [
            NodePauseAgentView(
                agent_id=str(agent.get("agent_id") or ""),
                role=agent.get("role"),
                task_id=agent.get("task_id"),
                pid=agent.get("pid"),
                harness=agent.get("harness"),
                state=str(agent.get("state") or "stale"),
                last_heartbeat=agent.get("last_heartbeat"),
                held_at=agent.get("held_at"),
            )
            for agent in status.get("agents") or []
        ]
        return NodePauseView(
            node_id=node_id,
            mode="ready",
            available=True,
            paused=bool(status.get("paused")),
            paused_at=status.get("paused_at"),
            paused_by=status.get("paused_by"),
            counts=dict(
                status.get("counts")
                or {"working": 0, "held": 0, "stale": 0}
            ),
            clean=bool(status.get("clean")),
            agents=agents,
        )


def build_ledger(
    engine: Engine,
    caller: CallerContext,
    query: dict[str, list[str]] | None = None,
    *,
    task_id: str | None = None,
    resolver: str | None = None,
    limit: int = 50,
) -> LedgerView:
    require_human(caller)
    from workflow_app.decisiveness import ledger_rows

    query = query or {}
    task_filter = task_id or (query.get("ledger_task") or [""])[0] or None
    resolver_filter = resolver or (
        query.get("ledger_resolver") or [""]
    )[0] or None
    with db_guard():
        try:
            rows = ledger_rows(
                engine, task_filter, resolver_filter, limit=limit
            )
            available = True
            reason = None
        except Exception as exc:  # noqa: BLE001 — pre-0022: no ledger yet
            if is_db_connection_error(exc):
                raise
            rows = []
            available = False
            reason = str(exc)
        counts = {"adopted": 0, "escalated": 0, "overridden": 0}
        views: list[LedgerRow] = []
        for row in rows:
            if row.get("status") in counts:
                counts[row["status"]] += 1
            views.append(
                LedgerRow(
                    resolution_id=row.get("resolution_id"),
                    task_id=row.get("task_id"),
                    slot_type=row.get("slot_type"),
                    slot_ref=row.get("slot_ref"),
                    summary=row.get("summary"),
                    resolution=row.get("resolution"),
                    resolved_by=row.get("resolved_by"),
                    evidence=row.get("evidence"),
                    confidence=row.get("confidence"),
                    status=row.get("status"),
                    author=row.get("author"),
                    filled_by=row.get("filled_by"),
                    created_at=row.get("created_at"),
                )
            )
        return LedgerView(
            rows=views,
            counts=counts,
            task_filter=task_filter,
            resolver_filter=resolver_filter,
            available=available,
            unavailable_reason=reason,
        )


def build_control_summary(
    engine: Engine, caller: CallerContext
) -> ControlSummaryView:
    require_human(caller)
    from workflow_app.summary import compose_summary

    with db_guard():
        entries = [
            entry
            for entry in compose_summary(engine)
            if entry["status"] not in ("DELIVERED", "CANCEL")
        ][:10]
        views: list[ControlSummaryEntry] = []
        for entry in entries:
            views.append(
                ControlSummaryEntry(
                    task_id=str(entry.get("task_id") or ""),
                    status=str(entry.get("status") or ""),
                    phase=entry.get("phase"),
                    report_link=str(entry.get("report_link") or ""),
                    purpose=str(entry.get("purpose") or ""),
                    blocker=entry.get("blocker"),
                    next_action=str(entry.get("next_action") or ""),
                    acceptance_outcome=str(
                        entry.get("acceptance_outcome") or ""
                    ),
                )
            )
        return ControlSummaryView(entries=views)


def build_status(engine: Engine, caller: CallerContext) -> StatusView:
    require_human(caller)
    with db_guard():
        by_status = engine.fetchall(
            "SELECT status, COUNT(*) AS n FROM tasks "
            "GROUP BY status ORDER BY status"
        )
        agents = engine.fetchall(
            "SELECT role, COUNT(*) AS n FROM agents "
            "GROUP BY role ORDER BY role"
        )
        pending = engine.fetchone(
            "SELECT COUNT(*) AS n FROM notices WHERE is_pending"
        )
        held = engine.fetchone(
            "SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD'"
        )
        held_inbox = engine.fetchone(
            "SELECT COUNT(*) AS n FROM inbox WHERE status = 'HELD'"
        )
        spawn_alerts = engine.fetchall(
            """SELECT notice_id, task_id, notice_type, body FROM notices
               WHERE is_pending AND notice_type IN
                     ('spawn_unavailable', 'spawn_dead_letter')
               ORDER BY notice_id"""
        )
        alerts: list[SpawnAlertView] = []
        for row in spawn_alerts:
            body = parse_json(row.get("body")) or {}
            message = (
                body.get("message")
                or body.get("error")
                or row.get("notice_type")
                or ""
            )
            alerts.append(
                SpawnAlertView(
                    notice_id=int(row["notice_id"]),
                    task_id=row.get("task_id"),
                    notice_type=str(row.get("notice_type") or ""),
                    message=str(message),
                )
            )
        return StatusView(
            by_status=[dict(row) for row in by_status],
            agents_by_role=[dict(row) for row in agents],
            pending_notices=int(pending["n"]) if pending else 0,
            held_decisions=int(held["n"]) if held else 0,
            held_inbox=int(held_inbox["n"]) if held_inbox else 0,
            spawn_alerts=alerts,
        )


def build_dashboard(
    engine: Engine,
    caller: CallerContext,
    node_id: str | None = None,
    *,
    query: dict[str, list[str]] | None = None,
) -> DashboardView:
    """Assemble every Dashboard section in one view-model."""
    require_human(caller)
    query = query or {}
    from workflow_app.board_views.summary import (
        build_summary,
        parse_summary_range,
    )
    from workflow_app.board_views.tasks import (
        TaskListFilters,
        build_task_list,
    )

    with db_guard():
        _label, days = parse_summary_range(query)
        filters = TaskListFilters.from_query(query, parse_area_type=False)
        task_list = build_task_list(engine, caller, filters)
        workers = [
            WorkerView(
                agent_id=row["agent_id"],
                task_id=row.get("task_id"),
                last_heartbeat=row.get("last_heartbeat"),
                live=True,
            )
            for row in living_workers(engine, caller)
        ]
        return DashboardView(
            node_id=node_id,
            strip=build_status_strip(engine, caller),
            node_pause=build_node_pause(engine, caller, node_id),
            warnings=migration_warnings(engine, caller),
            living_workers=workers,
            task_list=task_list,
            gates=build_gates(engine, caller),
            pending_area=build_pending_area(engine, caller),
            summary=build_summary(engine, caller, days),
            ledger=build_ledger(engine, caller, query),
            control_summary=build_control_summary(engine, caller),
            status=build_status(engine, caller),
        )


__all__ = [
    "build_control_summary",
    "build_dashboard",
    "build_gates",
    "build_ledger",
    "build_migration_warnings",
    "build_node_pause",
    "build_pending_area",
    "build_status",
    "build_status_strip",
]
