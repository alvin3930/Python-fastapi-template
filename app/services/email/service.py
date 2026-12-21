"""Encrypted email-outbox creation and SMTP delivery.

SMTP is deliberately kept out of request handlers. Authentication transactions
write the one-time token and encrypted email job atomically; the maintenance
worker delivers it with bounded retries.
"""

from __future__ import annotations

import json
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr
from urllib.parse import quote

import anyio
from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings
from app.database.entities.email_outbox import EmailOutbox
from utils.logger import log_event


class EmailPayloadError(ValueError):
    """Encrypted outbox data could not be authenticated or decoded."""


class EmailService:
    __slots__ = ("_settings", "_fernet")

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._fernet = Fernet(settings.email_outbox_encryption_key.reveal().encode("ascii"))

    def verification_url(self, token: str) -> str:
        return f"{self._settings.auth_frontend_base_url}/verify-email#token={quote(token, safe='')}"

    def password_reset_url(self, token: str) -> str:
        return (
            f"{self._settings.auth_frontend_base_url}/reset-password#token={quote(token, safe='')}"
        )

    def enqueue_verification(self, recipient: str, token: str) -> EmailOutbox:
        url = self.verification_url(token)
        body = (
            "A request was made to register this email address.\n\n"
            f"Verify your email address using this link:\n{url}\n\n"
            f"This link expires in {self._settings.email_verification_ttl_seconds // 3600} hours.\n"
            "If you did not create this account, you can ignore this message."
        )
        return self._new_outbox(recipient, "email_verification", "Verify your email address", body)

    def enqueue_password_reset(self, recipient: str, token: str) -> EmailOutbox:
        url = self.password_reset_url(token)
        body = (
            "A password reset was requested for this account.\n\n"
            f"Choose a new password using this link:\n{url}\n\n"
            f"This link expires in {self._settings.password_reset_ttl_seconds // 60} minutes.\n"
            "If you did not request a password reset, ignore this message."
        )
        return self._new_outbox(recipient, "password_reset", "Reset your password", body)

    def _new_outbox(
        self, recipient: str, message_type: str, subject: str, body: str
    ) -> EmailOutbox:
        payload = json.dumps(
            {"subject": subject, "body": body},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return EmailOutbox(
            recipient=recipient,
            message_type=message_type,
            encrypted_payload=self._fernet.encrypt(payload),
            status="pending",
            attempts=0,
            available_at=datetime.now(UTC),
        )

    def decrypt_payload(self, encrypted_payload: bytes) -> tuple[str, str]:
        try:
            payload = json.loads(self._fernet.decrypt(encrypted_payload).decode("utf-8"))
            subject, body = payload["subject"], payload["body"]
            if not isinstance(subject, str) or not isinstance(body, str):
                raise TypeError("subject/body must be strings")
            return subject, body
        except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise EmailPayloadError("Encrypted email payload is invalid") from exc

    async def deliver_payload(self, *, recipient: str, encrypted_payload: bytes) -> None:
        if not self._settings.smtp_host:
            raise RuntimeError("SMTP_HOST is not configured")
        subject, body = self.decrypt_payload(encrypted_payload)
        message = EmailMessage()
        message["From"] = formataddr(
            (self._settings.smtp_from_name, self._settings.smtp_from_email)
        )
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(body)
        await anyio.to_thread.run_sync(self._send_sync, message)
        log_event(
            "email.delivery.sent",
            tag="EMAIL",
            attributes={"recipient_domain": recipient.rpartition("@")[2]},
        )

    def _send_sync(self, message: EmailMessage) -> None:
        settings = self._settings
        client_type = smtplib.SMTP_SSL if settings.smtp_use_ssl else smtplib.SMTP
        with client_type(
            settings.smtp_host,
            settings.smtp_port,
            timeout=settings.smtp_timeout_seconds,
        ) as client:
            client.ehlo()
            if settings.smtp_starttls:
                client.starttls()
                client.ehlo()
            if settings.smtp_username:
                client.login(settings.smtp_username, settings.smtp_password.reveal())
            client.send_message(message)
