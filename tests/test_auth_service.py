from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.database import entities  # noqa: F401
from app.database.base import Base
from app.services.auth.service import AuthenticationError, AuthService


@pytest.mark.asyncio
async def test_register_verify_login_refresh_reuse_reset_and_login_again(monkeypatch) -> None:
    pytest.importorskip("aiosqlite")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("AUTH_REQUIRE_EMAIL_VERIFICATION", "true")
    monkeypatch.setenv("SMTP_HOST", "")
    settings = Settings.from_environment()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async with sessions() as session:
        auth = AuthService(session, settings)
        registration = await auth.register(
            email="Test.User@example.com",
            password="correct horse battery staple 2026",
            display_name="  Test User  ",
        )
        assert registration.created is True
        assert registration.development_verification_url
        verify_token = urlsplit(registration.development_verification_url).fragment.removeprefix(
            "token="
        )
        user = await auth.verify_email(verify_token)
        assert user.email == "test.user@example.com"
        assert user.email_verified_at is not None

        user, first = await auth.login(
            email="TEST.USER@example.com",
            password="correct horse battery staple 2026",
            ip_hash=None,
            user_agent="test-suite",
        )
        assert first.refresh_token
        assert first.csrf_token

        _, second = await auth.refresh(first.refresh_token, ip_hash=None, user_agent="test-suite")
        assert second.refresh_token != first.refresh_token

        # A rotated refresh token must never become valid again. Reuse revokes the
        # full family, including the replacement session.
        with pytest.raises(AuthenticationError):
            await auth.refresh(first.refresh_token, ip_hash=None, user_agent="test-suite")
        with pytest.raises(AuthenticationError):
            await auth.refresh(second.refresh_token, ip_hash=None, user_agent="test-suite")

        recovery = await auth.request_password_reset("test.user@example.com")
        assert recovery.development_reset_url
        reset_token = urlsplit(recovery.development_reset_url).fragment.removeprefix("token=")
        await auth.confirm_password_reset(
            raw_token=reset_token,
            new_password="another strong passphrase 2026",
        )
        _, third = await auth.login(
            email="test.user@example.com",
            password="another strong passphrase 2026",
            ip_hash=None,
            user_agent=None,
        )
        assert third.access_token

        with pytest.raises(AuthenticationError):
            await auth.confirm_password_reset(
                raw_token=reset_token,
                new_password="third strong passphrase 2026",
            )

    await engine.dispose()


@pytest.mark.asyncio
async def test_existing_email_registration_is_non_enumerating(monkeypatch) -> None:
    pytest.importorskip("aiosqlite")
    monkeypatch.setenv("APP_ENV", "test")
    settings = Settings.from_environment()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        auth = AuthService(session, settings)
        first = await auth.register(
            email="same@example.com", password="long-enough-password-123", display_name=None
        )
        duplicate = await auth.register(
            email="same@example.com", password="long-enough-password-123", display_name=None
        )
        assert first.created is True
        assert duplicate.created is False
        assert duplicate.development_verification_url is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_password_change_invalidates_all_existing_sessions(monkeypatch) -> None:
    pytest.importorskip("aiosqlite")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("AUTH_REQUIRE_EMAIL_VERIFICATION", "false")
    settings = Settings.from_environment()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        auth = AuthService(session, settings)
        await auth.register(
            email="change@example.com", password="starting passphrase 2026", display_name=None
        )
        user, issued = await auth.login(
            email="change@example.com",
            password="starting passphrase 2026",
            ip_hash=None,
            user_agent=None,
        )
        await auth.change_password(
            user=user,
            current_password="starting passphrase 2026",
            new_password="updated passphrase 2026",
        )
        with pytest.raises(AuthenticationError):
            await auth.refresh(issued.refresh_token, ip_hash=None, user_agent=None)
        with pytest.raises(AuthenticationError):
            await auth.login(
                email="change@example.com",
                password="starting passphrase 2026",
                ip_hash=None,
                user_agent=None,
            )
        _, new_session = await auth.login(
            email="change@example.com",
            password="updated passphrase 2026",
            ip_hash=None,
            user_agent=None,
        )
        assert new_session.refresh_token
    await engine.dispose()


@pytest.mark.asyncio
async def test_registration_commits_encrypted_email_outbox_with_verification_token(
    monkeypatch,
) -> None:
    pytest.importorskip("aiosqlite")
    from sqlalchemy import select

    from app.database.entities.email_outbox import EmailOutbox
    from app.services.email.service import EmailService

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("AUTH_REQUIRE_EMAIL_VERIFICATION", "true")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    settings = Settings.from_environment()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async with sessions() as session:
        auth = AuthService(session, settings)
        result = await auth.register(
            email="queued@example.test",
            password="a long, unique passphrase for email queue 2026",
            display_name="Queued",
        )
        assert result.created
        assert result.development_verification_url is None
        outbox = await session.scalar(select(EmailOutbox))
        assert outbox is not None
        assert outbox.status == "pending"
        assert outbox.attempts == 0
        subject, body = EmailService(settings).decrypt_payload(outbox.encrypted_payload)
        assert subject == "Verify your email address"
        assert "queued@example.test" not in body
        assert "#token=" in body

    await engine.dispose()
