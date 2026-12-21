"""Signed double-submit CSRF tokens for cookie-authenticated state changes."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from app.config import Settings


def issue_csrf_token(settings: Settings) -> str:
    timestamp = str(int(time.time()))
    nonce = secrets.token_urlsafe(24)
    message = f"{timestamp}.{nonce}".encode("ascii")
    signature = hmac.new(
        settings.csrf_secret_key.reveal().encode(), message, hashlib.sha256
    ).hexdigest()
    return f"{timestamp}.{nonce}.{signature}"


def validate_csrf_token(
    settings: Settings, cookie_token: str | None, header_token: str | None
) -> bool:
    if not cookie_token or not header_token or not hmac.compare_digest(cookie_token, header_token):
        return False
    try:
        timestamp, nonce, supplied_signature = cookie_token.split(".", 2)
        issued_at = int(timestamp)
    except (ValueError, TypeError):
        return False
    now = int(time.time())
    if issued_at > now + 60 or now - issued_at > settings.csrf_token_ttl_seconds or not nonce:
        return False
    message = f"{timestamp}.{nonce}".encode("ascii")
    expected = hmac.new(
        settings.csrf_secret_key.reveal().encode(), message, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, supplied_signature)
