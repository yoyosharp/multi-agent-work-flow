"""Board BFF (FastAPI, read-only) — Phase 2.

Chỉ import được khi extra ``board`` đã cài (fastapi/uvicorn/pydantic).
Core, MCP, CLI và daemon không import package này.
"""

from __future__ import annotations

from workflow_app.bff.app import create_app, serve_bff

__all__ = ["create_app", "serve_bff"]
