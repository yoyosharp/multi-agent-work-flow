"""Kênh SSE ``GET /api/board/v1/events`` — chỉ đọc, phát invalidation hint.

Hợp đồng §5: ``text/event-stream``, cùng origin, heartbeat comment mỗi 25 s,
sự kiện ``board.invalidate`` với ``{scopes, reason, at}``. Nguồn dữ liệu là
poll DB ngắn (mặc định 3 s) so sánh marker rẻ tiền (max ``updated_at`` mỗi
scope, số decision HELD, cờ pause, số inbox/notices đang chờ). Không ghi DB,
không bảng mới, không LISTEN/NOTIFY.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator, Callable

from workflow_app.db import Engine

# Chu kỳ poll và nhịp heartbeat theo hợp đồng §5 (bơm qua app.state để test
# rút ngắn mà không đổi mặc định vận hành).
DEFAULT_POLL_SECONDS = 3.0
DEFAULT_HEARTBEAT_SECONDS = 25.0

# Một truy vấn rẻ cho mỗi marker; tất cả đều là SELECT chỉ đọc.
_MARKER_SQL: dict[str, str] = {
    "tasks": "SELECT count(*) AS n, max(updated_at) AS m FROM tasks",
    "task_rows": (
        "SELECT task_id, status, phase, updated_at FROM tasks "
        "ORDER BY task_id"
    ),
    "decisions": (
        "SELECT count(*) FILTER (WHERE status = 'HELD') AS held, "
        "max(updated_at) AS m FROM decisions"
    ),
    "nodes": (
        "SELECT count(*) FILTER (WHERE paused) AS paused, "
        "max(updated_at) AS m FROM nodes"
    ),
    "agents": (
        "SELECT count(*) AS n, max(last_heartbeat) AS hb, "
        "max(held_at) AS held, max(updated_at) AS m FROM agents"
    ),
    "inbox": "SELECT count(*) AS n FROM inbox WHERE status = 'HELD'",
    "notices": "SELECT count(*) AS n FROM notices WHERE is_pending",
    "artifacts": (
        "SELECT task_id, count(*) AS n, max(updated_at) AS m "
        "FROM artifacts GROUP BY task_id ORDER BY task_id"
    ),
    "pending_items": (
        "SELECT count(*) AS n, max(updated_at) AS m FROM pending_items"
    ),
    "projects": "SELECT count(*) AS n, max(updated_at) AS m FROM projects",
    "config": "SELECT max(updated_at) AS m FROM config",
    "agent_roles": "SELECT max(updated_at) AS m FROM agent_roles",
    "helpers": (
        "SELECT count(*) AS n, max(updated_at) AS m FROM agents "
        "WHERE role = 'helper'"
    ),
    "ledger": "SELECT max(updated_at) AS m FROM slot_resolutions",
}


def _text(value: Any) -> str:
    if value is None:
        return "-"
    return str(value)


def _rows(engine: Engine, key: str) -> list[dict[str, Any]]:
    return engine.fetchall(_MARKER_SQL[key])


def compute_markers(engine: Engine) -> dict[str, str]:
    """Chụp marker hiện tại theo từng scope (chỉ đọc, một truy vấn/scope)."""
    tasks = _rows(engine, "tasks")
    task_rows = _rows(engine, "task_rows")
    decisions = _rows(engine, "decisions")
    nodes = _rows(engine, "nodes")
    agents = _rows(engine, "agents")
    inbox = _rows(engine, "inbox")
    notices = _rows(engine, "notices")
    artifacts = _rows(engine, "artifacts")
    pending = _rows(engine, "pending_items")
    projects = _rows(engine, "projects")
    config = _rows(engine, "config")
    agent_roles = _rows(engine, "agent_roles")
    helpers = _rows(engine, "helpers")
    ledger = _rows(engine, "ledger")

    def agg(rows: list[dict[str, Any]]) -> str:
        row = rows[0] if rows else {}
        return "|".join(f"{k}={_text(v)}" for k, v in row.items())

    tasks_marker = agg(tasks)
    decisions_marker = agg(decisions)
    nodes_marker = agg(nodes)
    agents_marker = agg(agents)
    inbox_marker = agg(inbox)
    notices_marker = agg(notices)
    pending_marker = agg(pending)
    projects_marker = agg(projects)
    settings_marker = f"config={agg(config)};roles={agg(agent_roles)}"
    helpers_marker = agg(helpers)
    ledger_marker = agg(ledger)

    task_markers: dict[str, str] = {}
    for row in task_rows:
        task_id = str(row.get("task_id"))
        task_markers[task_id] = "|".join(
            [
                "task",
                _text(row.get("status")),
                _text(row.get("phase")),
                _text(row.get("updated_at")),
            ]
        )
    for row in artifacts:
        task_id = str(row.get("task_id"))
        previous = task_markers.get(task_id, "")
        task_markers[task_id] = (
            f"{previous};art={_text(row.get('n'))}/{_text(row.get('m'))}"
        )

    markers: dict[str, str] = {
        "dashboard": ";".join(
            [
                f"tasks={tasks_marker}",
                f"decisions={decisions_marker}",
                f"nodes={nodes_marker}",
                f"agents={agents_marker}",
                f"inbox={inbox_marker}",
                f"notices={notices_marker}",
            ]
        ),
        "tasks": tasks_marker,
        "gates": decisions_marker,
        "summary": (
            f"tasks={tasks_marker};decisions={decisions_marker}"
            f";projects={projects_marker}"
        ),
        "status": (
            f"nodes={nodes_marker};decisions={decisions_marker}"
            f";inbox={inbox_marker};notices={notices_marker}"
            f";agents={agents_marker}"
        ),
        "projects": projects_marker,
        "settings": settings_marker,
        "helpers": helpers_marker,
        "pending": pending_marker,
        "ledger": ledger_marker,
    }
    for task_id, marker in task_markers.items():
        markers[f"task:{task_id}"] = marker
    return markers


def diff_scopes(previous: dict[str, str], current: dict[str, str]) -> list[str]:
    """Các scope có marker đổi (kể cả scope mới xuất hiện / biến mất)."""
    changed = [
        scope
        for scope in set(previous) | set(current)
        if previous.get(scope) != current.get(scope)
    ]
    return sorted(changed)


def invalidate_event(scopes: list[str], reason: str, at: int) -> str:
    """Định dạng một sự kiện ``board.invalidate`` đúng hợp đồng §5."""
    payload = {"scopes": scopes, "reason": reason, "at": int(at)}
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: board.invalidate\ndata: {data}\n\n"


def open_snapshot(
    engine_factory: Callable[[str], Any], dsn: str
) -> dict[str, str]:
    """Chụp marker đầu tiên; lỗi kết nối nổi lên để route map 503 trước byte đầu."""
    engine = engine_factory(dsn)
    try:
        return compute_markers(engine)
    finally:
        try:
            engine.close()
        except Exception:  # noqa: BLE001 — đóng lỗi không che lỗi chính
            pass


async def event_stream(
    engine_factory: Callable[[str], Any],
    dsn: str,
    first_snapshot: dict[str, str],
    *,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
    clock: Callable[[], int] | None = None,
) -> AsyncIterator[str]:
    """Sinh sự kiện SSE: diff marker -> ``board.invalidate``, im lặng -> keepalive.

    Generator async để huỷ được ngay khi client ngắt (``CancelledError`` tại
    điểm ``await``), tránh treo thread như generator đồng bộ.
    """
    now = clock or (lambda: int(time.time()))
    previous = dict(first_snapshot)
    last_emit = time.monotonic()
    while True:
        await asyncio.sleep(poll_seconds)
        try:
            current = await asyncio.to_thread(open_snapshot, engine_factory, dsn)
        except Exception:  # noqa: BLE001 — DB rớt giữa chừng: kết thúc stream
            return
        scopes = diff_scopes(previous, current)
        previous = current
        if scopes:
            last_emit = time.monotonic()
            yield invalidate_event(scopes, "db_poll", now())
            continue
        if time.monotonic() - last_emit >= heartbeat_seconds:
            last_emit = time.monotonic()
            yield ": keepalive\n\n"
