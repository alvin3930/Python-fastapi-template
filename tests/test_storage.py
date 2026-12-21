from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from app.services.storage.storage_api import create_storage_api


def _configure_local_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("STORAGE_ENABLED", "true")
    monkeypatch.setenv("STORAGE_DEFAULT_TARGET", "local-primary")
    monkeypatch.setenv("STORAGE_TRANSFER_CONCURRENCY", "2")
    targets = [
        {
            "name": "local-primary",
            "provider": "local",
            "root": str(tmp_path / "primary"),
            "prefix": "tenant-a/",
        },
        {
            "name": "local-archive",
            "provider": "local",
            "root": str(tmp_path / "archive"),
        },
    ]
    monkeypatch.setenv("STORAGE_TARGETS_JSON", json.dumps(targets))
    jobs = [
        {
            "name": "replicate-documents",
            "source": "local-primary",
            "destinations": ["local-archive"],
            "prefix": "documents",
            "interval_seconds": 3600,
        }
    ]
    monkeypatch.setenv("STORAGE_BACKUP_JOBS_JSON", json.dumps(jobs))


@pytest.mark.asyncio
async def test_named_local_targets_route_and_run_backup_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_local_targets(monkeypatch, tmp_path)
    settings = Settings.from_environment()
    storage = create_storage_api(settings.storage)
    source_file = tmp_path / "input.txt"
    source_file.write_text("storage payload", encoding="utf-8")
    downloaded = tmp_path / "downloaded.txt"

    try:
        assert storage.default_target == "local-primary"
        assert set(storage.targets) == {"local-primary", "local-archive"}

        await storage.upload_file(source_file, "documents/report.txt")
        assert await storage.exists("documents/report.txt", target="local-primary")

        report = await storage.run_backup_job_once("replicate-documents")
        assert report.objects_discovered == 1
        assert report.uploads_succeeded == 1
        assert report.failures == ()

        await storage.download_file(
            "documents/report.txt", downloaded, target="local-archive"
        )
        assert downloaded.read_text(encoding="utf-8") == "storage payload"
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_local_storage_rejects_path_traversal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_local_targets(monkeypatch, tmp_path)
    storage = create_storage_api(Settings.from_environment().storage)
    source_file = tmp_path / "input.txt"
    source_file.write_text("blocked", encoding="utf-8")

    try:
        with pytest.raises(ValueError, match="empty|relative|traversal|segments"):
            await storage.upload_file(source_file, "../outside.txt")
    finally:
        await storage.close()


def test_storage_configuration_and_nested_secrets_are_immutable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_local_targets(monkeypatch, tmp_path)
    settings = Settings.from_environment()

    with pytest.raises(AttributeError):
        settings.storage.enabled = False  # type: ignore[misc]
    with pytest.raises(AttributeError):
        settings.storage.targets[0].config.root = tmp_path  # type: ignore[misc]
    with pytest.raises(AttributeError):
        settings.database_url._SecretValue__value = "modified"  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        del settings.database_url._SecretValue__value  # type: ignore[attr-defined]

    storage = create_storage_api(settings.storage)
    try:
        with pytest.raises(AttributeError, match="immutable"):
            storage._default_target = "local-archive"  # type: ignore[misc]
    finally:
        import asyncio

        asyncio.run(storage.close())


def test_storage_backup_configuration_rejects_source_as_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_local_targets(monkeypatch, tmp_path)
    jobs = [
        {
            "name": "invalid-replica",
            "source": "local-primary",
            "destinations": ["local-primary"],
            "interval_seconds": 3600,
        }
    ]
    monkeypatch.setenv("STORAGE_BACKUP_JOBS_JSON", json.dumps(jobs))

    with pytest.raises(ValueError, match="not its source"):
        Settings.from_environment()
