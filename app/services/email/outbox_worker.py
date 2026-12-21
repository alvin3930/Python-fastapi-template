"""Lease-based worker for durable email delivery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select

from app.config import Settings, get_settings
from app.database.entities.email_outbox import EmailOutbox
from app.database.session_maker.async_session import get_async_sessionmaker
from app.services.email.service import EmailService
from utils.logger import log_event

_BATCH_SIZE = 10
_LEASE_SECONDS = 60
_MAX_ATTEMPTS = 5
_MAX_BACKOFF_SECONDS = 900


async def deliver_email_outbox_batch(settings: Settings | None = None) -> int:
    """Claim and deliver one bounded batch; safe to retry after process crashes.

    Delivery is at-least-once: if the SMTP server accepts a message and the
    process crashes before the database marks it sent, the lease expires and a
    retry may send a duplicate. Action links themselves remain single-use.
    """
    config = settings or get_settings()
    if not config.smtp_host:
        return 0

    session_factory = get_async_sessionmaker()
    now = datetime.now(UTC)
    claimed: list[tuple[str, str, bytes, int, str]] = []
    # Rows are sent sequentially. Size the lease for a full batch so a second
    # replica cannot reclaim a later row while the first worker is still on it.
    lease_seconds = max(
        _LEASE_SECONDS,
        int(config.smtp_timeout_seconds * (_BATCH_SIZE + 1) * 2) + 30,
    )
    async with session_factory() as session:
        statement = (
            select(EmailOutbox)
            .where(
                or_(
                    and_(EmailOutbox.status == "pending", EmailOutbox.available_at <= now),
                    and_(EmailOutbox.status == "sending", EmailOutbox.lease_until < now),
                )
            )
            .order_by(EmailOutbox.available_at, EmailOutbox.created_at)
            .limit(_BATCH_SIZE)
            .with_for_update(skip_locked=True)
        )
        rows = (await session.scalars(statement)).all()
        for row in rows:
            row.status = "sending"
            row.lease_until = now + timedelta(seconds=lease_seconds)
            row.lease_id = uuid4().hex
            row.attempts += 1
            row.updated_at = now
            claimed.append(
                (
                    str(row.id),
                    row.recipient,
                    bytes(row.encrypted_payload),
                    row.attempts,
                    row.lease_id,
                )
            )
        await session.commit()

    mailer = EmailService(config)
    completed = 0
    for row_id, recipient, encrypted_payload, attempt, lease_id in claimed:
        try:
            await mailer.deliver_payload(
                recipient=recipient,
                encrypted_payload=encrypted_payload,
            )
        except Exception as exc:
            await _record_failure(
                session_factory,
                row_id=row_id,
                attempt=attempt,
                error_type=type(exc).__name__,
                lease_id=lease_id,
            )
        else:
            await _record_success(session_factory, row_id=row_id, lease_id=lease_id)
            completed += 1
    return completed


async def _record_success(session_factory, *, row_id: str, lease_id: str) -> None:
    now = datetime.now(UTC)
    async with session_factory() as session:
        row = await session.get(EmailOutbox, UUID(row_id))
        if row is None or row.status != "sending" or row.lease_id != lease_id:
            return
        row.status = "sent"
        row.sent_at = now
        row.lease_until = None
        row.lease_id = None
        row.last_error = None
        # Once the mail has been accepted, erase the encrypted bearer-token URL.
        row.encrypted_payload = b""
        row.updated_at = now
        await session.commit()


async def _record_failure(
    session_factory,
    *,
    row_id: str,
    attempt: int,
    error_type: str,
    lease_id: str,
) -> None:
    now = datetime.now(UTC)
    async with session_factory() as session:
        row = await session.get(EmailOutbox, UUID(row_id))
        if row is None or row.status != "sending" or row.lease_id != lease_id:
            return
        row.lease_until = None
        row.lease_id = None
        row.last_error = error_type[:80]
        row.updated_at = now
        if attempt >= _MAX_ATTEMPTS:
            row.status = "failed"
            row.encrypted_payload = b""
        else:
            delay = min(10 * (2 ** (attempt - 1)), _MAX_BACKOFF_SECONDS)
            row.status = "pending"
            row.available_at = now + timedelta(seconds=delay)
        await session.commit()
    log_event(
        "email.delivery.failed",
        level="WARNING",
        tag="EMAIL",
        attributes={"error_type": error_type[:80], "attempt": attempt},
    )
