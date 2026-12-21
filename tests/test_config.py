import pytest

from app.config import Settings


def test_environment_settings_are_immutable(monkeypatch) -> None:
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("PORT", "9010")
    settings = Settings.from_environment()
    assert settings.debug is True
    assert settings.port == 9010
    assert "********" in repr(settings.database_url)


def test_production_configuration_requires_explicit_secure_infrastructure(monkeypatch) -> None:
    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://app:secret@db.example.net:5432/app")
    monkeypatch.setenv(
        "SYNC_DATABASE_URL", "postgresql+pg8000://app:secret@db.example.net:5432/app"
    )
    monkeypatch.setenv("JWT_SECRET_KEY", "j" * 80)
    monkeypatch.setenv("CSRF_SECRET_KEY", "c" * 80)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.net")
    monkeypatch.setenv("SMTP_FROM_EMAIL", "noreply@example.net")
    monkeypatch.setenv("SMTP_STARTTLS", "true")
    monkeypatch.setenv("EMAIL_OUTBOX_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("AUTH_FRONTEND_BASE_URL", "https://app.example.net")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "true")
    monkeypatch.setenv("DOCS_ENABLED", "false")
    monkeypatch.setenv("REQUIRE_FREE_THREADING", "true")
    monkeypatch.setenv("ALLOWED_HOSTS", "api.example.net")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.net")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "10.0.0.10/32,127.0.0.1")

    settings = Settings.from_environment()
    assert settings.environment == "production"
    assert settings.require_free_threading is True
    assert settings.auth_cookie_secure is True
    assert settings.database_url.reveal().startswith("postgresql+asyncpg://")

    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    with pytest.raises(ValueError, match="FORWARDED_ALLOW_IPS"):
        Settings.from_environment()
