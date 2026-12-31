"""Lỗi hợp đồng BFF — một hình dạng lỗi duy nhất cho mọi phản hồi."""

from __future__ import annotations

import secrets
from typing import Any


def new_request_id() -> str:
    """Mã yêu cầu dạng ``bff-<16 hex>`` (hợp đồng §2)."""
    return "bff-" + secrets.token_hex(8)


class BffHttpError(Exception):
    """Lỗi HTTP có mã lỗi theo hợp đồng, dùng ở adapter và middleware."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = code
        self.message = message
        self.details = details or {}


def error_body(
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Thân lỗi đúng hình dạng ``{error: {code, message, details, request_id}}``."""
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id or new_request_id(),
        }
    }
