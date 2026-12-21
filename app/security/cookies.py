"""Cookie policy is centralized to prevent endpoint-specific drift."""

from __future__ import annotations

from fastapi import Response

from app.config import Settings


def set_auth_cookies(
    response: Response,
    settings: Settings,
    *,
    access_token: str,
    refresh_token: str,
    csrf_token: str,
) -> None:
    common = {
        "secure": settings.auth_cookie_secure,
        "samesite": settings.auth_cookie_samesite,
        "domain": settings.auth_cookie_domain,
    }
    response.set_cookie(
        settings.auth_cookie_access_name,
        access_token,
        max_age=settings.access_token_ttl_seconds,
        path="/",
        httponly=True,
        **common,
    )
    response.set_cookie(
        settings.auth_cookie_refresh_name,
        refresh_token,
        max_age=settings.refresh_token_ttl_seconds,
        path=f"{settings.api_prefix}/v1/auth",
        httponly=True,
        **common,
    )
    response.set_cookie(
        settings.auth_cookie_csrf_name,
        csrf_token,
        max_age=settings.csrf_token_ttl_seconds,
        path="/",
        httponly=False,
        **common,
    )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    common = {
        "secure": settings.auth_cookie_secure,
        "samesite": settings.auth_cookie_samesite,
        "domain": settings.auth_cookie_domain,
    }
    response.delete_cookie(settings.auth_cookie_access_name, path="/", httponly=True, **common)
    response.delete_cookie(
        settings.auth_cookie_refresh_name,
        path=f"{settings.api_prefix}/v1/auth",
        httponly=True,
        **common,
    )
    response.delete_cookie(settings.auth_cookie_csrf_name, path="/", httponly=False, **common)
