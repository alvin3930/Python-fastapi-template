from __future__ import annotations

import re
import time
from uuid import uuid4

from utils.logger import log_event

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class RequestAuditMiddleware:
    """Pure ASGI middleware: logs request lifecycle without buffering bodies."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", ()))
        supplied = headers.get(b"x-request-id", b"").decode("latin-1", errors="ignore")
        request_id = supplied if _REQUEST_ID.fullmatch(supplied) else uuid4().hex
        method = scope.get("method", "?")
        path = scope.get("path", "/")
        started = time.perf_counter()
        status_code = 500

        log_event(
            "http.request.started",
            level="INFO",
            tag="HTTP",
            request_id=request_id,
            attributes={"method": method, "path": path},
        )

        async def send_with_status(message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                response_headers = list(message.get("headers", ()))
                response_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        except Exception as exc:
            log_event(
                "http.request.failed",
                level="ERROR",
                tag="HTTP",
                request_id=request_id,
                attributes={
                    "method": method,
                    "path": path,
                    "exception_type": type(exc).__name__,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                },
            )
            raise
        finally:
            log_event(
                "http.request.completed",
                level="INFO" if status_code < 500 else "ERROR",
                tag="HTTP",
                request_id=request_id,
                attributes={
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                },
            )
