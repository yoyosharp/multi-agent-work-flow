"""Middleware bảo mật ASGI: Host/Origin allowlist, body cap, không CORS.

Chạy trước khi FastAPI định tuyến và tự phát thân lỗi theo hợp đồng
(host_refused / origin_refused / bad_request), không phụ thuộc handler route.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from workflow_app.bff.errors import error_body, new_request_id

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def parse_host_port(value: str) -> tuple[str, int | None]:
    """Tách ``Host`` header thành ``(hostname, port)``; thiếu port -> None."""
    raw = (value or "").strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return raw, None
        host = raw[1:end]
        rest = raw[end + 1:]
        if rest.startswith(":") and rest[1:].isdigit():
            return host, int(rest[1:])
        return host, None
    if ":" in raw:
        host, _, port_text = raw.rpartition(":")
        if port_text.isdigit():
            return host, int(port_text)
        return raw, None
    return raw, None


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class SecurityMiddleware:
    """Kiểm tra Host/Origin và giới hạn thân yêu cầu trước khi vào app."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost"),
        port: int = 8791,
        max_body_bytes: int = 262144,
    ) -> None:
        self.app = app
        self.allowed_hosts = tuple(h.lower() for h in allowed_hosts)
        self.port = int(port)
        self.max_body_bytes = int(max_body_bytes)

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request_id = new_request_id()
        state = scope.setdefault("state", {})
        state["bff_request_id"] = request_id

        headers: dict[str, str] = {}
        for raw_key, raw_value in scope.get("headers") or []:
            key = raw_key.decode("latin-1").lower()
            value = raw_value.decode("latin-1")
            if key in headers:
                headers[key] = f"{headers[key]}, {value}"
            else:
                headers[key] = value

        host_header = headers.get("host", "")
        host_name, host_port = parse_host_port(host_header)
        if host_name not in self.allowed_hosts or host_port != self.port:
            await self._send_error(
                send,
                403,
                "host_refused",
                "Host header is not allowed — localhost on the configured "
                "port only.",
                request_id,
            )
            return

        origin = headers.get("origin")
        if origin is not None:
            expected = {
                f"http://{allowed}:{self.port}"
                for allowed in self.allowed_hosts
            }
            if origin.strip().lower() not in expected:
                await self._send_error(
                    send,
                    403,
                    "origin_refused",
                    "Origin is not same-origin with this BFF.",
                    request_id,
                )
                return

        # Thân yêu cầu: chặn theo Content-Length trước, rồi đọc có giới hạn
        # (bao gồm chunked) để áp cap cho cả yêu cầu không đọc body.
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                await self._send_error(
                    send,
                    400,
                    "bad_request",
                    "Invalid Content-Length header.",
                    request_id,
                )
                return
            if declared > self.max_body_bytes:
                await self._send_error(
                    send,
                    413,
                    "bad_request",
                    f"Request body exceeds the {self.max_body_bytes} byte cap.",
                    request_id,
                )
                return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            chunk = message.get("body") or b""
            total += len(chunk)
            if total > self.max_body_bytes:
                await self._send_error(
                    send,
                    413,
                    "bad_request",
                    f"Request body exceeds the {self.max_body_bytes} byte cap.",
                    request_id,
                )
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body_bytes = b"".join(chunks)
        replayed = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {
                    "type": "http.request",
                    "body": body_bytes,
                    "more_body": False,
                }
            # Sau lần phát lại đầu tiên, chuyển tiếp receive gốc để
            # StreamingResponse nhận được ``http.disconnect`` khi client ngắt.
            return await receive()

        await self.app(scope, replay_receive, send)

    async def _send_error(
        self,
        send: Send,
        status: int,
        code: str,
        message: str,
        request_id: str,
    ) -> None:
        payload = _json_bytes(
            error_body(code, message, request_id=request_id)
        )
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": payload,
                "more_body": False,
            }
        )
