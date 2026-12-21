from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.router import router as api_router
from app.config import get_settings
from app.lifespan import lifespan
from app.middleware.request_audit import RequestAuditMiddleware
from app.middleware.request_limits import RequestBodyLimitMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.debug,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
    )
    # Middleware is inserted in reverse execution order: CORS is outermost so
    # even early 4xx responses receive CORS headers; request limits are logged;
    # TrustedHost checks the request before application routing.
    application.add_middleware(RequestBodyLimitMiddleware)
    application.add_middleware(RequestAuditMiddleware)
    application.add_middleware(SecurityHeadersMiddleware)
    if settings.allowed_hosts:
        application.add_middleware(
            TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts)
        )
    if settings.cors_allowed_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_allowed_origins),
            allow_credentials=settings.cors_allow_credentials,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-CSRF-Token"],
            expose_headers=["X-Request-ID"],
        )
    application.include_router(api_router)
    return application


app = create_app()
