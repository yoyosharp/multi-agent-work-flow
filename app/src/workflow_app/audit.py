"""Hash-chained audit recording.

Design (§3.5): the audit trail is DB rows; the hash is stored in the rows;
the gate tools recalculate the hash from the live/current record content and
compare it to the stored hash. Three points, none blocking:
(a) the hash covers only stable content (canonical form, no mutating
metadata); (b) a logged edit updates the stored hash atomically with the
edit + log entry (one transaction); (c) the chain is a real hash chain —
each row's hash includes the previous row's hash — so reordering or dropping
entries is detected, not just content changes.

The stable content of an audit row is (entity, entity_id, action, actor).
created_at is mutating metadata and is NOT covered by the hash. The chain
head is the previous row's row_hash; the first row chains from "GENESIS".
Call record_audit() inside the same transaction as the change it logs, so
the edit + log entry are atomic.
"""

from __future__ import annotations

import hashlib
from typing import Any

from workflow_app.db import Engine, now_epoch

GENESIS = "GENESIS"


def _row_hash(prev_hash: str, entity: str, entity_id: str, action: str, actor: str) -> str:
    """SHA-256 over the previous hash + the row's stable content."""
    canonical = "|".join([prev_hash, entity, entity_id, action, actor])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def record_audit(
    engine: Engine, entity: str, entity_id: str, action: str, actor: str
) -> dict[str, Any]:
    """Append one audit row, chained to the previous row's hash.

    Must be called inside the caller's transaction (the edit + log entry are
    atomic). Returns the inserted row (with row_hash and prev_hash).
    """
    prev = engine.fetchone(
        "SELECT row_hash FROM audit_trail ORDER BY audit_id DESC LIMIT 1"
    )
    prev_hash = prev["row_hash"] if prev is not None else GENESIS
    row_hash = _row_hash(prev_hash, entity, entity_id, action, actor)
    engine.execute(
        """INSERT INTO audit_trail (entity, entity_id, action, actor, row_hash, prev_hash,
                                    created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (entity, entity_id, action, actor, row_hash, prev_hash, now_epoch()),
    )
    row = engine.fetchone(
        "SELECT * FROM audit_trail WHERE row_hash = %s ORDER BY audit_id DESC LIMIT 1",
        (row_hash,),
    )
    assert row is not None  # inserted above, in the same transaction
    return row


def verify_chain(engine: Engine) -> dict[str, Any]:
    """Recompute the chain from GENESIS; report the first break, if any.

    Returns {"ok": True, "rows": N} or {"ok": False, "rows": N, "break_at": audit_id}.
    """
    rows = engine.fetchall(
        "SELECT audit_id, entity, entity_id, action, actor, row_hash, prev_hash "
        "FROM audit_trail ORDER BY audit_id"
    )
    prev_hash = GENESIS
    for row in rows:
        if row["prev_hash"] != prev_hash:
            return {"ok": False, "rows": len(rows), "break_at": row["audit_id"]}
        expected = _row_hash(
            prev_hash, row["entity"], row["entity_id"], row["action"], row["actor"]
        )
        if row["row_hash"] != expected:
            return {"ok": False, "rows": len(rows), "break_at": row["audit_id"]}
        prev_hash = row["row_hash"]
    return {"ok": True, "rows": len(rows)}
