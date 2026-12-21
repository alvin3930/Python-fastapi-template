from __future__ import annotations

import pytest

from app.config import Settings
from app.services.email.service import EmailPayloadError, EmailService


def test_auth_email_payload_is_encrypted_and_recoverable(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    settings = Settings.from_environment()
    mailer = EmailService(settings)
    one_time_token = "single-use-secret-token-0123456789"

    row = mailer.enqueue_verification("person@example.test", one_time_token)

    assert row.status == "pending"
    assert one_time_token.encode() not in row.encrypted_payload
    assert b"verify-email" not in row.encrypted_payload
    subject, body = mailer.decrypt_payload(row.encrypted_payload)
    assert subject == "Verify your email address"
    assert one_time_token in body
    assert "#token=" in body


def test_tampered_or_wrong_key_outbox_payload_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    settings = Settings.from_environment()
    mailer = EmailService(settings)
    row = mailer.enqueue_password_reset("person@example.test", "one-time-secret")

    with pytest.raises(EmailPayloadError):
        mailer.decrypt_payload(row.encrypted_payload[:-1] + b"x")
