from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, LargeBinary, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, UUIDPrimaryKeyMixin


class EmailOutbox(UUIDPrimaryKeyMixin, Base):
    """Durable, encrypted email delivery record.

    The encrypted payload contains the message subject/body, including any
    single-use action link. It is erased after delivery or permanent failure.
    """

    __tablename__ = "email_outbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'failed')", name="ck_email_outbox_status"
        ),
        CheckConstraint("attempts >= 0", name="ck_email_outbox_attempts_nonnegative"),
        CheckConstraint(
            "message_type IN ('email_verification', 'password_reset')",
            name="ck_email_outbox_message_type",
        ),
        CheckConstraint(
            "status <> 'sending' OR (lease_until IS NOT NULL AND lease_id IS NOT NULL)",
            name="ck_email_outbox_sending_lease_required",
        ),
        Index("ix_email_outbox_delivery", "status", "available_at", "lease_until"),
        Index("ix_email_outbox_created", "created_at"),
    )

    recipient: Mapped[str] = mapped_column(String(320), nullable=False)
    message_type: Mapped[str] = mapped_column(String(40), nullable=False)
    encrypted_payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'"), nullable=False
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )


__all__ = ["EmailOutbox"]
