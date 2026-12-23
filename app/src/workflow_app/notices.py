"""Change-signal notices (2026-12-23, fix-plan B5/B6).

Row changes that another seat must react to emit a pending notice, so
the change is a signal (wake-gate + Codex queue wake) instead of
something the other seat discovers by re-reading state:

- claim_change: grant / token_change / revoke / release of a claim,
  addressed to the affected other seat (plane on a worker's DECLARE,
  worker on ratify/release/revoke). The acting caller already has the
  synchronous return value; the notice is for the seat that does not.
- gate_released: a HELD decision released, addressed to the plane
  (the worker's signal is its RELEASED gate_decision inbox entry).

Bodies are small JSON objects naming the row ids; ack discipline is
the existing one (ack_notice what you acted on).
"""

from __future__ import annotations

import json
from typing import Any

from workflow_app.db import Engine, now_epoch


def emit_notice(
    engine: Engine,
    task_id: str | None,
    recipient_role: str,
    notice_type: str,
    body: dict[str, Any],
) -> None:
    """Insert one pending notice. Caller holds any transaction."""
    engine.execute(
        """INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at)
           VALUES (%s, %s, %s, %s, %s)""",
        (task_id, recipient_role, notice_type, json.dumps(body), now_epoch()),
    )


def claim_change_notice(
    engine: Engine,
    event: str,
    *,
    task_id: str,
    claim_id: int,
    worker_id: str | None,
    phase: str | None,
    status: str,
    recipient_role: str,
    resource_tokens: list[str] | None = None,
    previous_tokens: list[str] | None = None,
    reason: str | None = None,
) -> None:
    """One claim_change notice for grant/token_change/revoke/release."""
    body: dict[str, Any] = {
        "event": event,
        "task_id": task_id,
        "claim_id": claim_id,
        "worker_id": worker_id,
        "phase": phase,
        "status": status,
    }
    if resource_tokens is not None:
        body["resource_tokens"] = resource_tokens
    if previous_tokens is not None:
        body["previous_resource_tokens"] = previous_tokens
    if reason:
        body["reason"] = reason
    emit_notice(engine, task_id, recipient_role, "claim_change", body)
