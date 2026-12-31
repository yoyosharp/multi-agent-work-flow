"""Summary aggregates and CSV export, matching the legacy board shape."""

from __future__ import annotations

from typing import Any

from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.dto import SUMMARY_RANGES, SummaryView
from workflow_app.board_views.errors import db_guard
from workflow_app.board_views.queries import living_workers
from workflow_app.db import Engine, epoch_to_iso, now_epoch


def parse_summary_range(
    query: dict[str, list[str]] | None,
) -> tuple[str, int | None]:
    query = query or {}
    raw = (query.get("range") or ["all"])[0]
    for label, days in SUMMARY_RANGES:
        if raw == label:
            return label, days
    return "all", None


def _token_rows(
    engine: Engine, since_epoch: int | None
) -> list[dict[str, Any]]:
    exists = engine.fetchone(
        "SELECT 1 AS ok FROM information_schema.tables "
        "WHERE table_name = 'token_usage'"
    )
    if exists is None:
        return []
    where = "WHERE day_epoch >= %s" if since_epoch is not None else ""
    params = [since_epoch] if since_epoch is not None else []
    return engine.fetchall(
        f"""SELECT day_epoch, SUM(calls) AS calls, SUM(fresh) AS fresh,
                   SUM(cache_read) AS cache_read,
                   SUM(cache_creation) AS cache_creation,
                   SUM(output_tokens) AS output_tokens
            FROM token_usage {where}
            GROUP BY day_epoch ORDER BY day_epoch""",
        params,
    )


def build_summary(
    engine: Engine,
    caller: CallerContext,
    days: int | None = None,
    *,
    query: dict[str, list[str]] | None = None,
) -> SummaryView:
    require_human(caller)
    if query is not None and days is None:
        _label, days = parse_summary_range(query)
    with db_guard():
        now = now_epoch()
        since = now - days * 86400 if days else None
        task_where = "WHERE created_at >= %s" if since else ""
        task_params = [since] if since else []
        by_status = {
            row["status"]: int(row["n"])
            for row in engine.fetchall(
                f"SELECT status, COUNT(*) AS n FROM tasks {task_where} "
                "GROUP BY status",
                task_params,
            )
        }
        total = sum(by_status.values())
        delivered = by_status.get("DELIVERED", 0)
        gates = engine.fetchone(
            """SELECT COUNT(*) AS n, MIN(created_at) AS oldest
               FROM decisions WHERE status = 'HELD'"""
        )
        workers = len(living_workers(engine, caller))
        today = now - (now % 86400)
        token_days = _token_rows(engine, since)
        fresh_today = sum(
            int(row["fresh"] or 0) for row in _token_rows(engine, today)
        )
        weeks = max(1, min(6, (days + 6) // 7)) if days else 6
        trend: list[dict[str, Any]] = []
        for back in range(weeks - 1, -1, -1):
            start = (
                today
                - ((today // 86400 + 3) % 7) * 86400
                - back * 7 * 86400
            )
            end = start + 7 * 86400
            created = engine.fetchone(
                "SELECT COUNT(*) AS n FROM tasks "
                "WHERE created_at >= %s AND created_at < %s",
                (start, end),
            )["n"]
            done = engine.fetchone(
                """SELECT COUNT(*) AS n FROM tasks
                   WHERE status = 'DELIVERED'
                   AND updated_at >= %s AND updated_at < %s""",
                (start, end),
            )["n"]
            trend.append(
                {
                    "week_start": start,
                    "created": int(created or 0),
                    "delivered": int(done or 0),
                }
            )
        projects = engine.fetchall(
            """SELECT p.project_id,
                      COUNT(t.task_id) AS total,
                      SUM(CASE WHEN t.status = 'DELIVERED' THEN 1 ELSE 0 END)
                          AS delivered,
                      SUM(CASE WHEN t.status = 'ON_STALE' THEN 1 ELSE 0 END)
                          AS stale,
                      (SELECT COUNT(*) FROM decisions d JOIN tasks dt
                         ON dt.task_id = d.task_id
                        WHERE dt.project_id = p.project_id
                          AND d.status = 'HELD') AS gates
               FROM projects p LEFT JOIN tasks t
                 ON t.project_id = p.project_id
               GROUP BY p.project_id ORDER BY p.project_id"""
        )
        return SummaryView(
            by_status=by_status,
            total=total,
            delivered=delivered,
            delivered_pct=round(100 * delivered / total) if total else 0,
            on_stale=by_status.get("ON_STALE", 0),
            gates=int(gates["n"]) if gates else 0,
            gate_oldest_age_days=(
                max(0, (now - gates["oldest"]) // 86400)
                if gates and gates.get("oldest")
                else None
            ),
            workers=workers,
            fresh_today=fresh_today,
            token_days=[dict(row) for row in token_days],
            trend=trend,
            projects=[dict(row) for row in projects],
        )


def build_summary_csv(
    engine: Engine,
    caller: CallerContext,
    query: dict[str, list[str]] | None = None,
    *,
    days: int | None = None,
) -> str:
    require_human(caller)
    if days is None:
        _label, days = parse_summary_range(query)
    data = build_summary(engine, caller, days)
    lines = ["section,key,value"]
    lines.append(f"kpi,total_tasks,{data.total}")
    lines.append(f"kpi,delivered_pct,{data.delivered_pct}")
    lines.append(f"kpi,on_stale,{data.on_stale}")
    lines.append(f"kpi,pending_gates,{data.gates}")
    lines.append(f"kpi,living_workers,{data.workers}")
    lines.append(f"kpi,fresh_tokens_today,{data.fresh_today}")
    for status, count in sorted(data.by_status.items()):
        lines.append(f"status,{status},{count}")
    for row in data.token_days:
        day = (epoch_to_iso(row["day_epoch"]) or "")[:10]
        lines.append(f"tokens,{day},{int(row['fresh'] or 0)}")
    for project in data.projects:
        lines.append(
            f"project,{project['project_id']},"
            f"{project['delivered'] or 0}/{project['total'] or 0}"
        )
    return "\n".join(lines) + "\n"


__all__ = [
    "SUMMARY_RANGES",
    "build_summary",
    "build_summary_csv",
    "parse_summary_range",
]
