"""Filesystem storage with path traversal and symlink escape protection."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from app.config import LocalStorageConfig
from app.services.storage.interfaces import StorageObject
from app.services.storage.keys import join_key, normalize_key, strip_prefix


class LocalStorage:
    def __init__(self, config: LocalStorageConfig) -> None:
        self._root = config.root.expanduser().resolve()
        self._prefix = config.prefix
        self._root.mkdir(parents=True, exist_ok=True)
        if not self._root.is_dir():
            raise NotADirectoryError(self._root)

    def _path(self, key: str) -> Path:
        clean = normalize_key(join_key(self._prefix, key))
        path = (self._root / Path(*clean.split("/"))).resolve()
        if not path.is_relative_to(self._root):
            raise ValueError("Storage key resolves outside the configured local root")
        return path

    async def upload_file(
        self, source: Path, key: str, *, content_type: str | None = None
    ) -> None:
        await asyncio.to_thread(self._upload, source, key)

    def _upload(self, source: Path, key: str) -> None:
        if not source.is_file():
            raise FileNotFoundError(source)
        destination = self._path(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.",
            suffix=".partial",
            dir=destination.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            shutil.copyfile(source, temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    async def download_file(self, key: str, destination: Path) -> None:
        await asyncio.to_thread(self._download, key, destination)

    def _download(self, key: str, destination: Path) -> None:
        source = self._path(key)
        if not source.is_file() or source.is_symlink():
            raise FileNotFoundError(key)
        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".partial", dir=destination.parent
        )
        os.close(handle)
        temporary = Path(temporary_name)
        try:
            shutil.copyfile(source, temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    async def delete_file(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, missing_ok=True)

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._exists, key)

    def _exists(self, key: str) -> bool:
        path = self._path(key)
        return path.is_file() and not path.is_symlink()

    async def list_objects(self, prefix: str = "") -> list[StorageObject]:
        return await asyncio.to_thread(self._list, prefix)

    def _list(self, prefix: str) -> list[StorageObject]:
        clean_prefix = normalize_key(prefix, allow_empty=True)
        internal_prefix = join_key(self._prefix, clean_prefix, allow_empty_key=True)
        results: list[StorageObject] = []
        for path in self._root.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            key = path.relative_to(self._root).as_posix()
            if internal_prefix and not (
                key == internal_prefix or key.startswith(f"{internal_prefix}/")
            ):
                continue
            public_key = strip_prefix(key, self._prefix)
            if not public_key:
                continue
            stat = path.stat()
            results.append(
                StorageObject(
                    key=public_key,
                    size=stat.st_size,
                    modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
                )
            )
        results.sort(key=lambda item: item.key)
        return results

    async def close(self) -> None:
        return None
