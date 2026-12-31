"""Token-usage collector: harness transcripts -> token_usage aggregates.

Calculation (2026-12-31 redesign, CommandCode billing shape):
INPUT ALL = uncached + cache-read + cache-write; cost is
cost-weighted per class — cost = (uncached*input_rate +
cache_read*cache_read_rate + cache_write*cache_write_rate +
output*output_rate)/1M, peak windows multiply rates. Cache-read is
~2% of the input rate on DeepSeek Flash, so a raw token/cache ratio
misstates spend; cold misses (cache_read=0 on a large input) are
counted separately. Classifier traffic (DeepSeek-route classified
requests) is its own category, never ignored or folded into
workflow. Provider/gateway accounting remains billing ground truth;
transcript fields are the per-class inputs to the same formula.

Ground truth is the harness transcript (design Layer 3 Q2). Claude
transcripts (~/.claude/projects/**/*.jsonl) carry per-message usage;
the collector dedupes by message id, aggregates per (session, day),
maps the session cwd to a registered project on this node, and upserts
into token_usage — re-ingest of a changed file replaces its aggregate,
so collection is idempotent. Watermarks (path, size, mtime) live in
token_ingest_state so unchanged files are skipped and backup/restore
does not re-ingest. Codex transcripts are a different format: not
collected yet (rows simply absent), flagged in the report.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from workflow_app.db import Engine, use_actor

HEARTBEAT_BYTE_CAP = 8 * 1024 * 1024

# Relative rate weights (input rate = 1.0). Defaults from CommandCode
# DeepSeek Flash: cache-read 2% of input, output 4x input; cache-write
# 1.25x (Luna shape; DeepSeek lists no cache-write rate).
RATE_WEIGHTS = {"uncached": 1.0, "cache_read": 0.02,
                "cache_write": 1.25, "output": 4.0}
CATEGORIES = ("workflow", "classifier")


def categorize(model: str | None, row: dict[str, Any] | None = None) -> str:
    """Classifier is a category, not noise: DeepSeek-route classified
    requests and anything explicitly labelled classifier."""
    text = " ".join(str(x or "") for x in (
        model, (row or {}).get("type"), (row or {}).get("category"))).lower()
    if "classifier" in text or "deepseek" in text:
        return "classifier"
    return "workflow"


def cost_weighted(usage: dict[str, Any], *, peak: bool = False,
                  weights: dict[str, float] | None = None) -> float:
    """Cost-weighted input-equivalent tokens for one usage bucket.
    Accepts transcript names (fresh/cache_read/cache_creation/
    output_tokens) or provider names (uncached/cache_write/output).
    Peak multiplies every rate (CommandCode peak = 2x)."""
    w = {**RATE_WEIGHTS, **(weights or {})}
    uncached = usage.get("uncached", usage.get("fresh", 0)) or 0
    cache_read = usage.get("cache_read", 0) or 0
    cache_write = usage.get("cache_write",
                            usage.get("cache_creation", 0)) or 0
    output = usage.get("output", usage.get("output_tokens", 0)) or 0
    total = (uncached * w["uncached"] + cache_read * w["cache_read"]
             + cache_write * w["cache_write"] + output * w["output"])
    return total * (2.0 if peak else 1.0)


def summarize_categories(rows: list[dict[str, Any]], *,
                         peak: bool = False) -> dict[str, Any]:
    """Per-category totals + cost-weighted share + cold misses.
    Rows carry category/calls/fresh/cache_read/cache_creation/
    output_tokens (cold_miss_calls optional)."""
    out: dict[str, Any] = {}
    for cat in CATEGORIES:
        sel = [r for r in rows if (r.get("category") or "workflow") == cat]
        agg = {k: sum(int(r.get(k) or 0) for r in sel) for k in
               ("calls", "fresh", "cache_read", "cache_creation",
                "output_tokens", "cold_miss_calls")}
        agg["input_all"] = agg["fresh"] + agg["cache_read"] + agg["cache_creation"]
        agg["cache_ratio"] = (agg["cache_read"] / agg["input_all"]
                              if agg["input_all"] else 0.0)
        agg["cost_weighted"] = cost_weighted(agg, peak=peak)
        out[cat] = agg
    total_cost = sum(v["cost_weighted"] for v in out.values()) or 1.0
    for agg in out.values():
        agg["cost_share"] = agg["cost_weighted"] / total_cost
    out["total_cost_weighted"] = total_cost if rows else 0.0
    return out


def _day_epoch(timestamp: str | None, fallback_mtime: float) -> int:
    if timestamp:
        try:
            moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            day = moment.astimezone(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0)
            return int(day.timestamp())
        except ValueError:
            pass
    day = datetime.fromtimestamp(fallback_mtime, tz=timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return int(day.timestamp())


def parse_claude_transcript(path: Path) -> dict[tuple[str, int, str], dict[str, Any]]:
    """Aggregate one transcript per (session_id, day_epoch, category).

    Dedupes repeated usage lines by message id (first wins). Lines
    without usage are ignored; a malformed line never aborts the file.
    """
    aggregates: dict[tuple[str, int, str], dict[str, Any]] = {}
    seen_messages: set[str] = set()
    fallback_mtime = path.stat().st_mtime
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            message = row.get("message")
            if not isinstance(message, dict):
                continue
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue
            message_id = message.get("id")
            if message_id:
                if message_id in seen_messages:
                    continue
                seen_messages.add(str(message_id))
            session_id = str(row.get("sessionId") or path.stem)
            day = _day_epoch(row.get("timestamp"), fallback_mtime)
            category = categorize(message.get("model"), row)
            bucket = aggregates.setdefault((session_id, day, category), {
                "cwd": row.get("cwd"), "category": category, "calls": 0,
                "fresh": 0, "cache_read": 0, "cache_creation": 0,
                "output_tokens": 0, "cold_miss_calls": 0,
            })
            if not bucket.get("cwd") and row.get("cwd"):
                bucket["cwd"] = row["cwd"]
            bucket["calls"] += 1
            bucket["fresh"] += int(usage.get("input_tokens") or 0)
            bucket["cache_read"] += int(usage.get("cache_read_input_tokens") or 0)
            bucket["cache_creation"] += int(
                usage.get("cache_creation_input_tokens") or 0)
            bucket["output_tokens"] += int(usage.get("output_tokens") or 0)
            if not usage.get("cache_read_input_tokens") and \
                    int(usage.get("input_tokens") or 0) > 0:
                bucket["cold_miss_calls"] += 1
    return aggregates


def _project_for_cwd(engine: Engine, node_id: str, cwd: str | None) -> str | None:
    if not cwd:
        return None
    rows = engine.fetchall(
        "SELECT project_id, repo FROM project_locations WHERE node_id = %s",
        (node_id,),
    )
    best: tuple[int, str] | None = None
    cwd_norm = str(Path(cwd))
    for row in rows:
        repo = str(Path(row["repo"]))
        if cwd_norm == repo or cwd_norm.startswith(repo.rstrip("/") + "/"):
            if best is None or len(repo) > best[0]:
                best = (len(repo), row["project_id"])
    return best[1] if best else None


def collect_tokens(
    engine: Engine,
    node_id: str,
    claude_dir: Path | None = None,
    byte_cap: int | None = None,
) -> dict[str, Any]:
    """Collect Claude transcript usage for this node. Returns a report.

    byte_cap bounds bytes of NEW files started per call (heartbeat
    drain); a single file always completes once started, so a huge
    transcript cannot starve. Unchanged files (size+mtime watermark)
    are skipped. Errors per file are collected, never raised.
    """
    use_actor("system")
    root = claude_dir or (Path.home() / ".claude" / "projects")
    report: dict[str, Any] = {
        "files_seen": 0, "files_ingested": 0, "files_skipped": 0,
        "files_deferred": 0, "rows_upserted": 0, "bytes_parsed": 0,
        "errors": [], "codex": "not collected (transcript format not parsed yet)",
    }
    if not root.is_dir():
        report["errors"].append(f"transcript dir not found: {root}")
        return report
    spent = 0
    for path in sorted(root.rglob("*.jsonl")):
        report["files_seen"] += 1
        try:
            stat = path.stat()
        except OSError as exc:
            report["errors"].append(f"{path}: {exc}")
            continue
        watermark = engine.fetchone(
            """SELECT size_bytes, mtime_epoch FROM token_ingest_state
               WHERE node_id = %s AND harness = 'claude' AND path = %s""",
            (node_id, str(path)),
        )
        if (watermark is not None
                and watermark["size_bytes"] == stat.st_size
                and watermark["mtime_epoch"] == int(stat.st_mtime)):
            report["files_skipped"] += 1
            continue
        if byte_cap is not None and spent > 0 and spent + stat.st_size > byte_cap:
            report["files_deferred"] += 1
            continue
        try:
            aggregates = parse_claude_transcript(path)
        except OSError as exc:
            report["errors"].append(f"{path}: {exc}")
            continue
        spent += stat.st_size
        report["bytes_parsed"] += stat.st_size
        with engine.transaction():
            for (session_id, day, category), bucket in aggregates.items():
                project_id = _project_for_cwd(engine, node_id, bucket.get("cwd"))
                engine.execute(
                    """INSERT INTO token_usage
                         (node_id, harness, session_id, project_id, day_epoch,
                          category, calls, fresh, cache_read, cache_creation,
                          output_tokens, cold_miss_calls)
                       VALUES (%s, 'claude', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (node_id, harness, session_id, day_epoch, category)
                       DO UPDATE SET project_id = EXCLUDED.project_id,
                         calls = EXCLUDED.calls, fresh = EXCLUDED.fresh,
                         cache_read = EXCLUDED.cache_read,
                         cache_creation = EXCLUDED.cache_creation,
                         output_tokens = EXCLUDED.output_tokens,
                         cold_miss_calls = EXCLUDED.cold_miss_calls""",
                    (node_id, session_id, project_id, day, category,
                     bucket["calls"], bucket["fresh"], bucket["cache_read"],
                     bucket["cache_creation"], bucket["output_tokens"],
                     bucket["cold_miss_calls"]),
                )
                report["rows_upserted"] += 1
            engine.execute(
                """INSERT INTO token_ingest_state
                     (node_id, harness, path, size_bytes, mtime_epoch)
                   VALUES (%s, 'claude', %s, %s, %s)
                   ON CONFLICT (node_id, harness, path)
                   DO UPDATE SET size_bytes = EXCLUDED.size_bytes,
                     mtime_epoch = EXCLUDED.mtime_epoch""",
                (node_id, str(path), stat.st_size, int(stat.st_mtime)),
            )
        report["files_ingested"] += 1
    return report
