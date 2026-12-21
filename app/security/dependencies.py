"""Authentication dependencies for cookie sessions and explicit bearer clients."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from jwt import InvalidTokenError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database.dependencies import get_async_db_session
from app.database.entities.auth_session import AuthSession
from app.database.entities.user import User
from app.security.tokens import decode_access_token, parse_claim_uuid


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication is required",
        headers={"WWW-Authenticate": "Bearer"},
    )


@dataclass(frozen=True, slots=True)
class AuthenticatedContext:
    user: User
    session_id: UUID


async def get_current_auth_context(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedContext:
    token = request.cookies.get(settings.auth_cookie_access_name)
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        raise _unauthorized()
    try:
        claims = decode_access_token(settings, token)
        user_id = parse_claim_uuid(claims, "sub")
        session_id = parse_claim_uuid(claims, "sid")
        raw_auth_version = claims["ver"]
        if (
            isinstance(raw_auth_version, bool)
            or not isinstance(raw_auth_version, int)
            or raw_auth_version < 0
        ):
            raise InvalidTokenError("Invalid auth version claim")
        auth_version = raw_auth_version
    except (InvalidTokenError, ValueError, TypeError, KeyError):
        raise _unauthorized() from None

    now = datetime.now(UTC)
    result = await session.execute(
        select(User)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(
            User.id == user_id,
            User.is_active.is_(True),
            User.auth_version == auth_version,
            AuthSession.id == session_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise _unauthorized()
    if settings.require_email_verification and user.email_verified_at is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Email verification is required"
        )
    return AuthenticatedContext(user=user, session_id=session_id)


async def get_current_user(
    context: Annotated[AuthenticatedContext, Depends(get_current_auth_context)],
) -> User:
    return context.user


CurrentAuth = Annotated[AuthenticatedContext, Depends(get_current_auth_context)]
CurrentUser = Annotated[User, Depends(get_current_user)]
