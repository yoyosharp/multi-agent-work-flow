"""Bộ nhớ đệm Idempotency-Key trong tiến trình (hợp đồng §2, §7 #1).

Cửa sổ 10 phút, tối đa 512 mục, khoá theo (key, method, path). Chỉ lưu
kết quả thành công (2xx): replay trả lại nguyên vẹn, không chạy lại
service (không nhân đôi ledger/audit/notice). Từ chối không lưu vì
không có tác dụng phụ và domain check sẽ từ chối lại y hệt.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any, Iterator

WINDOW_SECONDS = 600
MAX_ENTRIES = 512


class IdempotencyStore:
    """Dedupe in-memory theo cửa sổ thời gian, an toàn đa luồng."""

    def __init__(
        self,
        *,
        window_seconds: int = WINDOW_SECONDS,
        max_entries: int = MAX_ENTRIES,
    ) -> None:
        self.window_seconds = int(window_seconds)
        self.max_entries = int(max_entries)
        self._entries: "OrderedDict[tuple[str, str, str], tuple[int, int, Any]]" = (
            OrderedDict()
        )
        self._inflight: dict[str, list[Any]] = {}
        self._lock = threading.Lock()

    def _evict(self, now: int) -> None:
        while self._entries:
            key, (stored_at, _status, _body) = next(iter(self._entries.items()))
            if now - stored_at > self.window_seconds:
                self._entries.popitem(last=False)
                continue
            break
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    def get(
        self, key: str | None, method: str, path: str, now: int
    ) -> tuple[int, Any] | None:
        if not key:
            return None
        lookup = (str(key), str(method), str(path))
        with self._lock:
            entry = self._entries.get(lookup)
            if entry is None:
                return None
            stored_at, status, body = entry
            if now - stored_at > self.window_seconds:
                self._entries.pop(lookup, None)
                return None
            self._entries.move_to_end(lookup)
            return status, body

    def put(
        self,
        key: str | None,
        method: str,
        path: str,
        status: int,
        body: Any,
        now: int,
    ) -> None:
        if not key:
            return
        if not (200 <= int(status) < 300):
            return
        lookup = (str(key), str(method), str(path))
        with self._lock:
            self._entries[lookup] = (int(now), int(status), body)
            self._entries.move_to_end(lookup)
            self._evict(int(now))

    @contextmanager
    def key_lock(self, key: str | None) -> Iterator[None]:
        """Tuần tự hoá hai yêu cầu trùng key trong cùng tiến trình."""
        if not key:
            yield
            return
        with self._lock:
            entry = self._inflight.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                self._inflight[key] = entry
            entry[1] += 1
        lock: threading.Lock = entry[0]
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._lock:
                entry[1] -= 1
                if entry[1] == 0 and self._inflight.get(key) is entry:
                    self._inflight.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
