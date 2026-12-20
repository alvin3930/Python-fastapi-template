"""One compact dependency facade for request-scoped business services."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.dependencies import get_async_db_session
from app.services.auth.service import AuthService
from app.services.oauth.service import OAuthService
from app.services.passkey.service import PasskeyService


@dataclass(slots=True)
class ServiceEntrypoint:
    auth: AuthService
    passkey: PasskeyService
    oauth: OAuthService


def get_service_entrypoint(
    session: Annotated[AsyncSession, Depends(get_async_db_session)],
) -> ServiceEntrypoint:
    """Inject this once; routers stay thin and share the same service facade."""
    return ServiceEntrypoint(
        auth=AuthService(session),
        passkey=PasskeyService(),
        oauth=OAuthService(),
    )
