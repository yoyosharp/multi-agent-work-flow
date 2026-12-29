"""General info and MCP registration view-models with secret redaction."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.dto import (
    GeneralInfoView,
    McpHarnessView,
    McpRegistrationView,
    SettingsView,
)
from workflow_app.board_views.errors import db_guard
from workflow_app.db import Engine

_SECRET_KEY_RE = re.compile(
    r"(secret|token|password|passwd|pwd|api[_-]?key|credential|auth)",
    re.IGNORECASE,
)
_URI_CREDENTIAL_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9+.\-]*://)([^/@\s]+)@"
)
_REDACTED = "***"


def node_id_from_config(config: Any) -> str | None:
    node_file = Path(config.run_dir) / "node_id"
    if not node_file.is_file():
        return None
    value = node_file.read_text(encoding="utf-8").strip()
    return value or None


def redact_uri(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return _URI_CREDENTIAL_RE.sub(
        lambda match: f"{match.group(1)}{_REDACTED}@", value
    )


def redact_mcp_entry(entry: Any) -> Any:
    """Redact env/headers values, secret-like keys, and URI credentials."""
    if isinstance(entry, dict):
        out: dict[str, Any] = {}
        for key, value in entry.items():
            key_text = str(key)
            lowered = key_text.lower()
            if lowered in ("env", "headers"):
                if isinstance(value, dict):
                    out[key_text] = {
                        str(item_key): _REDACTED for item_key in value
                    }
                else:
                    out[key_text] = _REDACTED
            elif _SECRET_KEY_RE.search(key_text):
                out[key_text] = _REDACTED
            else:
                out[key_text] = redact_mcp_entry(value)
        return out
    if isinstance(entry, list):
        return [redact_mcp_entry(item) for item in entry]
    if isinstance(entry, str):
        return redact_uri(entry)
    return entry


def _version_tuple(version: str) -> tuple[Any, ...]:
    from workflow_app.mcp_server import _parse_version

    try:
        return _parse_version(version)
    except Exception:  # noqa: BLE001 — unparsable version never crashes read
        return (version,)


def build_general_info(
    engine: Engine,
    caller: CallerContext,
    config: Any,
) -> GeneralInfoView:
    require_human(caller)
    with db_guard():
        node_id = node_id_from_config(config)
        row = engine.fetchone(
            "SELECT meta_value FROM app_meta WHERE meta_key = 'app_version'"
        )
        db_version = row["meta_value"] if row is not None else None
        node_row = (
            engine.fetchone(
                "SELECT app_version FROM nodes WHERE node_id = %s",
                (node_id,),
            )
            if node_id is not None
            else None
        )
        node_version = str(config.app_version)
        if db_version is None:
            banner_kind = "none"
        elif _version_tuple(node_version) < _version_tuple(str(db_version)):
            banner_kind = "bad"
        elif _version_tuple(node_version) > _version_tuple(str(db_version)):
            banner_kind = "ok_ahead"
        else:
            banner_kind = "ok_match"
        db_dsn = getattr(config, "db_dsn", "") or ""
        return GeneralInfoView(
            node_id=node_id,
            node_version=node_version,
            db_version=db_version,
            node_recorded_version=(
                node_row.get("app_version")
                if node_row is not None and node_row.get("app_version")
                else None
            ),
            harness=str(getattr(config, "harness", "") or ""),
            board_host=str(getattr(config, "board_host", "") or ""),
            board_port=int(getattr(config, "board_port", 0) or 0),
            run_dir=str(getattr(config, "run_dir", "") or ""),
            banner_kind=banner_kind,
            db_target=redact_uri(db_dsn) if db_dsn else None,
        )


def build_mcp_registration(caller: CallerContext) -> McpRegistrationView:
    require_human(caller)
    from workflow_app.bootstrap import harness_detected, mcp_registration_entry

    labels = {"claude": "Claude Code", "codex": "Codex"}
    config_ref = {
        "claude": "~/.claude.json mcpServers.workflow",
        "codex": "~/.codex/config.toml mcp_servers.workflow",
    }
    harnesses: list[McpHarnessView] = []
    for harness in ("claude", "codex"):
        detected = harness_detected(harness)
        entry = mcp_registration_entry(harness)
        harnesses.append(
            McpHarnessView(
                harness=harness,
                label=labels[harness],
                detected=bool(detected),
                registered=entry is not None,
                entry=redact_mcp_entry(entry) if entry is not None else None,
                config_ref=config_ref[harness],
            )
        )
    return McpRegistrationView(harnesses=harnesses)


def build_settings(
    engine: Engine,
    caller: CallerContext,
    config: Any,
    tab: str = "general",
) -> SettingsView:
    require_human(caller)
    return SettingsView(
        tab=tab,
        general=build_general_info(engine, caller, config),
        mcp=build_mcp_registration(caller),
    )


__all__ = [
    "build_general_info",
    "build_mcp_registration",
    "build_settings",
    "node_id_from_config",
    "redact_mcp_entry",
    "redact_uri",
]
