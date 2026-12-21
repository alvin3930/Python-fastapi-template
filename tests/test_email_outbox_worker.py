from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.database import entities  # noqa: F401
from app.database.base import Base
from app.database.entities.email_outbox import EmailOutbox
from app.services.email.service import EmailService


@pytest.mark.asyncio
async def test_outbox_worker_marks_delivered_payload_as_sent(monkeypatch) -> None:
    pytest.importorskip("aiosqlite")
    import app.services.email.outbox_worker as worker

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    settings = Settings.from_environment()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(worker, "get_async_sessionmaker", lambda: sessions)

    async with sessions() as session:
        session.add(
            EmailService(settings).enqueue_password_reset("worker@example.test", "one-time-token")
        )
        await session.commit()

    delivered: list[tuple[str, bytes]] = []

    async def fake_delivery(self, *, recipient: str, encrypted_payload: bytes) -> None:
        delivered.append((recipient, encrypted_payload))

    monkeypatch.setattr(EmailService, "deliver_payload", fake_delivery)
    assert await worker.deliver_email_outbox_batch(settings) == 1
    assert len(delivered) == 1

    async with sessions() as session:
        row = await session.scalar(select(EmailOutbox))
        assert row is not None
        assert row.status == "sent"
        assert row.sent_at is not None
        assert row.encrypted_payload == b""
        assert row.lease_until is None
        assert row.lease_id is None

    await engine.dispose()
