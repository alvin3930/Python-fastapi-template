"""JWT access tokens and opaque, random refresh/action-token primitives."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import jwt
from jwt import InvalidTokenError

from app.config import Settings

ALGORITHM = "HS256"


def opaque_token() -> str:
    return secrets.token_urlsafe(48)


def hash_opaque_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_access_token(
    settings: Settings, *, user_id: UUID, session_id: UUID, auth_version: int
) -> tuple[str, int]:
    now = int(datetime.now(UTC).timestamp())
    expires = now + settings.access_token_ttl_seconds
    payload = {
        "sub": str(user_id),
        "sid": str(session_id),
        "jti": secrets.token_urlsafe(18),
        "ver": auth_version,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "nbf": now,
        "exp": expires,
    }
    encoded = jwt.encode(payload, settings.jwt_secret_key.reveal(), algorithm=ALGORITHM)
    return encoded, settings.access_token_ttl_seconds


def decode_access_token(settings: Settings, token: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        settings.jwt_secret_key.reveal(),
        algorithms=[ALGORITHM],
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        options={"require": ["exp", "iat", "nbf", "sub", "sid", "jti", "ver"]},
        leeway=5,
    )


def parse_claim_uuid(claims: dict[str, Any], name: str) -> UUID:
    try:
        return UUID(str(claims[name]))
    except (KeyError, ValueError, TypeError) as exc:
        raise InvalidTokenError(f"Invalid {name} claim") from exc
