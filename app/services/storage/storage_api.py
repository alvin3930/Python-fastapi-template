"""Runtime storage router and bounded file-replication service.

Provider imports are deliberately explicit: remove an unused provider import and its
registry entry when pruning providers from a deployment.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType

from app.config import Storage, StorageBackupJob
from app.services.storage.aws_s3 import AWSS3Storage
from app.services.storage.azure_blob import AzureBlobStorage
from app.services.storage.azure_files import AzureFilesStorage
from app.services.storage.gcp import GCPStorage
from app.services.storage.interfaces import BackupReport, StorageBackend, StorageObject
from app.services.storage.keys import normalize_key
from app.services.storage.local import LocalStorage
from app.services.storage.supabase import SupabaseStorage


class StorageAPI:
    """Immutable target registry with explicit runtime target selection."""

    __slots__ = (
        "_backends",
        "_default_target",
        "_jobs",
        "_transfer_concurrency",
        "_sealed",
    )

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_sealed", False):
            raise AttributeError("StorageAPI runtime configuration is immutable")
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        if getattr(self, "_sealed", False):
            raise AttributeError("StorageAPI runtime configuration is immutable")
        object.__delattr__(self, name)

    def __init__(
        self,
        backends: dict[str, StorageBackend],
        *,
        default_target: str,
        backup_jobs: tuple[StorageBackupJob, ...] = (),
        transfer_concurrency: int = 4,
    ) -> None:
        if default_target not in backends:
            raise ValueError(f"Default storage target {default_target!r} is not registered")
        if transfer_concurrency < 1:
            raise ValueError("transfer_concurrency must be positive")
        self._backends = MappingProxyType(dict(backends))
        self._default_target = default_target
        self._jobs = MappingProxyType({job.name: job for job in backup_jobs})
        self._transfer_concurrency = transfer_concurrency
        object.__setattr__(self, "_sealed", True)

    @property
    def targets(self) -> tuple[str, ...]:
        return tuple(self._backends)

    @property
    def default_target(self) -> str:
        return self._default_target

    def _backend(self, target: str | None) -> StorageBackend:
        selected = target or self._default_target
        try:
            return self._backends[selected]
        except KeyError as exc:
            raise KeyError(f"Unknown storage target {selected!r}") from exc

    async def upload_file(
        self,
        source: Path,
        key: str,
        *,
        target: str | None = None,
        content_type: str | None = None,
    ) -> None:
        await self._backend(target).upload_file(
            Path(source), normalize_key(key), content_type=content_type
        )

    async def download_file(
        self, key: str, destination: Path, *, target: str | None = None
    ) -> None:
        await self._backend(target).download_file(normalize_key(key), Path(destination))

    async def delete_file(self, key: str, *, target: str | None = None) -> None:
        await self._backend(target).delete_file(normalize_key(key))

    async def exists(self, key: str, *, target: str | None = None) -> bool:
        return await self._backend(target).exists(normalize_key(key))

    async def list_objects(
        self, *, target: str | None = None, prefix: str = ""
    ) -> list[StorageObject]:
        return await self._backend(target).list_objects(prefix)

    async def backup_file(
        self,
        key: str,
        *,
        source: str,
        destinations: tuple[str, ...] | list[str],
        destination_key: str | None = None,
    ) -> BackupReport:
        key = normalize_key(key)
        if destination_key is not None:
            destination_key = normalize_key(destination_key)
        return await self._replicate(
            self._backend(source),
            (StorageObject(key=key, size=0),),
            source=source,
            destinations=tuple(destinations),
            destination_key=destination_key,
        )

    async def backup_prefix(
        self,
        *,
        source: str,
        destinations: tuple[str, ...] | list[str],
        prefix: str = "",
    ) -> BackupReport:
        destination_names = tuple(destinations)
        prefix = normalize_key(prefix, allow_empty=True)
        source_backend = self._backend(source)
        objects = await source_backend.list_objects(prefix)
        return await self._replicate(
            source_backend,
            tuple(objects),
            source=source,
            destinations=destination_names,
        )

    async def _replicate(
        self,
        source_backend: StorageBackend,
        objects: tuple[StorageObject, ...],
        *,
        source: str,
        destinations: tuple[str, ...],
        destination_key: str | None = None,
    ) -> BackupReport:
        if not destinations:
            raise ValueError("At least one backup destination is required")
        if len(set(destinations)) != len(destinations):
            raise ValueError("Backup destinations must be unique")
        if source in destinations:
            raise ValueError("A storage target cannot back itself up")
        destination_backends = {
            name: self._backend(name) for name in destinations
        }
        failures: list[str] = []
        success_count = 0
        counter_lock = asyncio.Lock()
        index_lock = asyncio.Lock()
        next_index = 0

        async def next_object() -> StorageObject | None:
            nonlocal next_index
            async with index_lock:
                if next_index >= len(objects):
                    return None
                item = objects[next_index]
                next_index += 1
                return item

        async def copy_one(item: StorageObject) -> None:
            nonlocal success_count
            temporary_dir = Path(await asyncio.to_thread(tempfile.mkdtemp))
            temporary_file = temporary_dir / "payload"
            try:
                await source_backend.download_file(item.key, temporary_file)
                target_key = destination_key or item.key
                for destination_name, backend in destination_backends.items():
                    try:
                        await backend.upload_file(
                            temporary_file,
                            target_key,
                            content_type=item.content_type,
                        )
                        async with counter_lock:
                            success_count += 1
                    except Exception as exc:
                        failures.append(
                            f"{item.key} -> {destination_name}: {type(exc).__name__}"
                        )
            except Exception as exc:
                failures.append(
                    f"{item.key}: source read failed ({type(exc).__name__})"
                )
            finally:
                await asyncio.to_thread(shutil.rmtree, temporary_dir, True)

        async def worker() -> None:
            while (item := await next_object()) is not None:
                await copy_one(item)

        worker_count = min(self._transfer_concurrency, len(objects))
        await asyncio.gather(*(worker() for _ in range(worker_count)))
        return BackupReport(
            source=source,
            destinations=destinations,
            objects_discovered=len(objects),
            uploads_succeeded=success_count,
            failures=tuple(failures),
        )

    async def run_backup_job(self, name: str) -> BackupReport:
        try:
            job = self._jobs[name]
        except KeyError as exc:
            raise KeyError(f"Unknown storage backup job {name!r}") from exc
        return await self.backup_prefix(
            source=job.source,
            destinations=job.destinations,
            prefix=job.prefix,
        )

    async def run_backup_job_once(self, name: str) -> BackupReport:
        """Run a configured scheduled job immediately, without waiting for its interval."""
        return await self.run_backup_job(name)

    async def close(self) -> None:
        results = await asyncio.gather(
            *(backend.close() for backend in self._backends.values()),
            return_exceptions=True,
        )
        errors = [result for result in results if isinstance(result, Exception)]
        cancellations = [
            result for result in results if isinstance(result, asyncio.CancelledError)
        ]
        if cancellations:
            raise cancellations[0]
        if errors:
            raise ExceptionGroup("One or more storage providers failed to close", errors)


def create_storage_api(config: Storage) -> StorageAPI:
    if not config.enabled:
        raise RuntimeError("Storage is disabled; set STORAGE_ENABLED=true to create StorageAPI")

    factories: dict[str, Callable[[object], StorageBackend]] = {
        "local": lambda value: LocalStorage(value),  # type: ignore[arg-type]
        "aws_s3": lambda value: AWSS3Storage(value),  # type: ignore[arg-type]
        "azure_blob": lambda value: AzureBlobStorage(value),  # type: ignore[arg-type]
        "azure_files": lambda value: AzureFilesStorage(value),  # type: ignore[arg-type]
        "gcp": lambda value: GCPStorage(value),  # type: ignore[arg-type]
        "supabase": lambda value: SupabaseStorage(value),  # type: ignore[arg-type]
    }
    backends: dict[str, StorageBackend] = {}
    for target in config.targets:
        factory = factories.get(target.provider)
        if factory is None:
            raise RuntimeError(
                f"Storage provider {target.provider!r} is not imported in storage_api.py"
            )
        backends[target.name] = factory(target.config)
    if not config.default_target:
        raise ValueError("STORAGE_DEFAULT_TARGET must be set when storage is enabled")
    return StorageAPI(
        backends,
        default_target=config.default_target,
        backup_jobs=config.backup_jobs,
        transfer_concurrency=config.transfer_concurrency,
    )


__all__ = ["StorageAPI", "create_storage_api"]
