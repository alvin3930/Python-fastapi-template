"""Provider-independent storage contracts and result types."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class StorageObject:
    key: str
    size: int
    content_type: str | None = None
    modified_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BackupReport:
    source: str
    destinations: tuple[str, ...]
    objects_discovered: int
    uploads_succeeded: int
    failures: tuple[str, ...]


class StorageBackend(Protocol):
    async def upload_file(
        self, source: Path, key: str, *, content_type: str | None = None
    ) -> None: ...

    async def download_file(self, key: str, destination: Path) -> None: ...

    async def delete_file(self, key: str) -> None: ...

    async def exists(self, key: str) -> bool: ...

    async def list_objects(self, prefix: str = "") -> list[StorageObject]: ...

    async def close(self) -> None: ...
