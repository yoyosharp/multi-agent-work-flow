"""v7 workflow application — application-driven orchestration.

The plane stays the orchestrator. The app holds the state, the tools, and the
DB; it provides deterministic tools via MCP/CLI that the plane calls. The plane
decides; the tool executes and reports back.

Design: ~/workspace/v7-design.md. Build plan: ~/workspace/v7-build-plan.md.
"""

__version__ = "7.0.0a0"
