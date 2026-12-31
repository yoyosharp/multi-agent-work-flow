"""Chuẩn hoá timestamp sang epoch giây cho mọi payload BFF."""

from __future__ import annotations

from typing import Any

from workflow_app.board_views.queries import to_epoch

# Các khoá thời gian không kết thúc bằng ``_at`` nhưng vẫn là epoch/ISO.
_EXTRA_TS_KEYS = frozenset({"last_heartbeat", "timestamp"})


def _is_timestamp_key(key: str) -> bool:
    return key.endswith("_at") or key in _EXTRA_TS_KEYS


def _convert(value: Any) -> tuple[bool, Any]:
    try:
        converted = to_epoch(value)
    except (TypeError, ValueError, OverflowError):
        return False, value
    if converted is None:
        return False, value
    return True, converted


def epochify(value: Any) -> Any:
    """Đệ quy đổi các trường thời gian sang epoch giây.

    Giá trị không đọc được giữ nguyên (không đoán, không làm hỏng DTO).
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _is_timestamp_key(key_text) and item is not None:
                ok, converted = _convert(item)
                out[key_text] = converted if ok else item
            else:
                out[key_text] = epochify(item)
        return out
    if isinstance(value, list):
        return [epochify(item) for item in value]
    return value
