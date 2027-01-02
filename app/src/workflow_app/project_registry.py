"""Đăng ký project dùng chung cho CLI ``init`` và Board BFF.

Chỉ dùng stdlib + ``workflow_app.db`` (không phụ thuộc web framework) để
``board_views`` import được mà không kéo theo fastapi/pydantic. Cùng một
câu SQL với ``cli.cmd_init``: tạo project row toàn cục (nếu chưa có), seed
config của project từ config global, rồi ghi location theo node ở
``cmd_init``.
"""

from __future__ import annotations

from typing import Any


def seed_project_config(engine: Any, project_id: str) -> None:
    """Seed config của project từ các dòng config global."""
    from workflow_app.db import now_epoch

    engine.execute(
        """INSERT INTO config (config_key, scope, project_id, config_value, updated_at)
           SELECT config_key, 'project', %s, config_value, %s
           FROM config WHERE scope = 'global'
           ON CONFLICT DO NOTHING""",
        (project_id, now_epoch()),
    )


def create_project_row(
    engine: Any,
    project_id: str,
    name: str | None = None,
    workflow_version: str | None = None,
) -> None:
    """Tạo project row (toàn cục — project_id duy nhất trên mọi node) và
    seed config. Idempotent (ON CONFLICT DO NOTHING)."""
    from workflow_app.db import now_epoch

    engine.execute(
        """INSERT INTO projects (project_id, name, workflow_version, created_at)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (project_id, name or project_id, workflow_version, now_epoch()),
    )
    seed_project_config(engine, project_id)


__all__ = ["create_project_row", "seed_project_config"]
