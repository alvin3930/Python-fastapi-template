from __future__ import annotations

from app.config import get_settings


class SecurityHeadersMiddleware:
    """Apply conservative browser security headers without touching response bodies."""

    def __init__(self, app) -> None:
        self.app = app
        self.settings = get_settings()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        docs_paths = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", ()))
                existing = {key.lower() for key, _ in headers}
                defaults = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                    (b"cross-origin-opener-policy", b"same-origin"),
                ]
                if path in docs_paths and self.settings.docs_enabled:
                    csp = (
                        "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
                    )
                else:
                    csp = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
                defaults.append((b"content-security-policy", csp.encode("ascii")))
                if self.settings.environment in {"staging", "production"}:
                    defaults.append(
                        (b"strict-transport-security", b"max-age=31536000; includeSubDomains")
                    )
                if path.startswith(f"{self.settings.api_prefix}/v1/auth"):
                    defaults.extend([(b"cache-control", b"no-store"), (b"pragma", b"no-cache")])
                for key, value in defaults:
                    if key not in existing:
                        headers.append((key, value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
