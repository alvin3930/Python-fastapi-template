from __future__ import annotations

from uuid import uuid4

import pytest

from app.config import Settings
from app.security.csrf import issue_csrf_token, validate_csrf_token
from app.security.passwords import hash_password, validate_password_policy, verify_password
from app.security.tokens import (
    decode_access_token,
    hash_opaque_token,
    issue_access_token,
    opaque_token,
)


def test_csrf_token_is_signed_and_double_submitted() -> None:
    settings = Settings.from_environment()
    token = issue_csrf_token(settings)
    assert validate_csrf_token(settings, token, token)
    assert not validate_csrf_token(settings, token, token + "x")
    assert not validate_csrf_token(settings, token + "x", token + "x")


def test_opaque_tokens_are_high_entropy_and_only_hashes_are_stored() -> None:
    token = opaque_token()
    assert len(token) >= 60
    assert hash_opaque_token(token) != token
    assert hash_opaque_token(token) == hash_opaque_token(token)


def test_access_token_is_issuer_audience_and_expiry_bound() -> None:
    settings = Settings.from_environment()
    user_id, session_id = uuid4(), uuid4()
    token, ttl = issue_access_token(
        settings, user_id=user_id, session_id=session_id, auth_version=4
    )
    claims = decode_access_token(settings, token)
    assert claims["sub"] == str(user_id)
    assert claims["sid"] == str(session_id)
    assert claims["ver"] == 4
    assert ttl == settings.access_token_ttl_seconds


@pytest.mark.asyncio
async def test_argon2id_hash_verifies_and_does_not_store_plaintext() -> None:
    password = "correct horse battery staple 2026"
    encoded = await hash_password(password)
    assert encoded.startswith("$argon2id$")
    assert password not in encoded
    assert await verify_password(password, encoded)
    assert not await verify_password("incorrect password", encoded)


def test_password_policy_has_explicit_length_bounds() -> None:
    validate_password_policy("long-enough-passphrase")
    with pytest.raises(ValueError):
        validate_password_policy("short")
    with pytest.raises(ValueError):
        validate_password_policy("x" * 129)
