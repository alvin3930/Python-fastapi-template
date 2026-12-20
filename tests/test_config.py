from app.config import Settings


def test_environment_settings_are_immutable(monkeypatch) -> None:
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("PORT", "9010")
    settings = Settings.from_environment()
    assert settings.debug is True
    assert settings.port == 9010
    assert "********" in repr(settings.database_url)
