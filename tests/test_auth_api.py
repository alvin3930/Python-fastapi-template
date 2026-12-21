from __future__ import annotations

from urllib.parse import urlsplit

import pytest


@pytest.mark.asyncio
async def test_registration_verification_cookie_login_refresh_logout(monkeypatch) -> None:
    pytest.importorskip("aiosqlite")
    import httpx
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("AUTH_REQUIRE_EMAIL_VERIFICATION", "true")
    monkeypatch.setenv("SMTP_HOST", "")

    from app.config import get_settings

    get_settings.cache_clear()
    from app.app import create_app
    from app.database import entities  # noqa: F401
    from app.database.base import Base
    from app.database.dependencies import get_async_db_session

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    application = create_app()
    application.dependency_overrides[get_async_db_session] = override_db
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        registration = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "api@example.com",
                "password": "long API passphrase 2026",
                "display_name": "API",
            },
        )
        assert registration.status_code == 202
        verification_url = registration.json()["development_verification_url"]
        token = urlsplit(verification_url).fragment.removeprefix("token=")
        verified = await client.post("/api/v1/auth/verify-email", json={"token": token})
        assert verified.status_code == 200

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "API@example.com", "password": "long API passphrase 2026"},
        )
        assert login.status_code == 200
        csrf = login.json()["csrf_token"]
        assert "access_token" not in login.json()
        assert client.cookies.get("access_token")

        profile = await client.get("/api/v1/auth/me")
        assert profile.status_code == 200
        assert profile.json()["email"] == "api@example.com"

        refreshed = await client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
        assert refreshed.status_code == 200
        csrf = refreshed.json()["csrf_token"]

        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost"
        ) as second_client:
            second_login = await second_client.post(
                "/api/v1/auth/login",
                json={"email": "api@example.com", "password": "long API passphrase 2026"},
            )
            assert second_login.status_code == 200
            sessions = await client.get("/api/v1/auth/sessions")
            assert sessions.status_code == 200
            assert len(sessions.json()["sessions"]) == 2
            other_session = next(
                item for item in sessions.json()["sessions"] if not item["is_current"]
            )
            revoked = await client.post(
                f"/api/v1/auth/sessions/{other_session['id']}/revoke",
                headers={"X-CSRF-Token": csrf},
            )
            assert revoked.status_code == 200
            assert (await second_client.get("/api/v1/auth/me")).status_code == 401
            assert (await client.get("/api/v1/auth/me")).status_code == 200

        signed_out = await client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
        assert signed_out.status_code == 200
        assert (await client.get("/api/v1/auth/me")).status_code == 401

    application.dependency_overrides.clear()
    await engine.dispose()
    get_settings.cache_clear()
