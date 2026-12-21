"""Azure Files share adapter using chunk-capable SDK file operations."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app.config import AzureFilesStorageConfig
from app.services.storage.interfaces import StorageObject
from app.services.storage.keys import join_key, normalize_key


class AzureFilesStorage:
    def __init__(self, config: AzureFilesStorageConfig) -> None:
        self._config = config
        self._service: Any | None = None
        self._share: Any | None = None

    def _share_client(self) -> Any:
        if self._share is None:
            try:
                from azure.storage.fileshare import ShareServiceClient
            except ImportError as exc:
                raise RuntimeError(
                    "Azure Files requires the optional azure-storage-file-share dependency"
                ) from exc
            if self._config.connection_string:
                self._service = ShareServiceClient.from_connection_string(
                    self._config.connection_string.reveal()
                )
            else:
                credential: str | None = None
                if self._config.account_key:
                    credential = self._config.account_key.reveal()
                elif self._config.sas_token:
                    credential = self._config.sas_token.reveal()
                elif self._config.use_default_credential:
                    try:
                        from azure.identity import DefaultAzureCredential
                    except ImportError as exc:
                        raise RuntimeError(
                            "Azure default credentials require the optional azure-identity dependency"
                        ) from exc
                    credential = DefaultAzureCredential()
                self._service = ShareServiceClient(
                    account_url=self._config.account_url, credential=credential
                )
            self._share = self._service.get_share_client(self._config.share_name)
        return self._share

    def _internal_path(self, key: str) -> str:
        base = join_key(
            self._config.directory_name,
            self._config.prefix,
            allow_empty_key=True,
        )
        return join_key(base, key)

    def _ensure_parent_directories(self, internal_key: str) -> None:
        parent = internal_key.rpartition("/")[0]
        if not parent:
            return
        from azure.core.exceptions import ResourceExistsError

        current: list[str] = []
        for segment in parent.split("/"):
            current.append(segment)
            directory = self._share_client().get_directory_client("/".join(current))
            try:
                directory.create_directory()
            except ResourceExistsError:
                pass

    async def upload_file(
        self, source: Path, key: str, *, content_type: str | None = None
    ) -> None:
        await asyncio.to_thread(self._upload, source, key)

    def _upload(self, source: Path, key: str) -> None:
        if not source.is_file():
            raise FileNotFoundError(source)
        internal = self._internal_path(key)
        self._ensure_parent_directories(internal)
        file_client = self._share_client().get_file_client(internal)
        # Azure Files upload_file creates a new file; remove an existing object first
        # so backup retries and ordinary writes have overwrite semantics.
        if file_client.exists():
            file_client.delete_file()
        with source.open("rb") as data:
            file_client.upload_file(data, length=source.stat().st_size)

    async def download_file(self, key: str, destination: Path) -> None:
        await asyncio.to_thread(self._download, key, destination)

    def _download(self, key: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        downloader = self._share_client().get_file_client(
            self._internal_path(key)
        ).download_file()
        with destination.open("wb") as handle:
            downloader.readinto(handle)

    async def delete_file(self, key: str) -> None:
        await asyncio.to_thread(
            self._share_client().get_file_client(self._internal_path(key)).delete_file
        )

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(
            self._share_client().get_file_client(self._internal_path(key)).exists
        )

    async def list_objects(self, prefix: str = "") -> list[StorageObject]:
        return await asyncio.to_thread(self._list, prefix)

    def _list(self, prefix: str) -> list[StorageObject]:
        from azure.core.exceptions import ResourceNotFoundError

        share = self._share_client()
        requested_prefix = normalize_key(prefix, allow_empty=True)
        configured_base = join_key(
            self._config.directory_name,
            self._config.prefix,
            allow_empty_key=True,
        )
        base = join_key(
            configured_base, requested_prefix, allow_empty_key=True
        )
        results: list[StorageObject] = []

        def walk(directory_path: str, relative: str) -> None:
            directory = share.get_directory_client(directory_path)
            try:
                items = directory.list_directories_and_files()
                for item in items:
                    name = item.name
                    child_relative = join_key(relative, name)
                    child_path = join_key(directory_path, name)
                    if item.is_directory:
                        walk(child_path, child_relative)
                    else:
                        public_key = join_key(requested_prefix, child_relative)
                        results.append(
                            StorageObject(
                                key=public_key,
                                size=int(getattr(item, "size", 0) or 0),
                            )
                        )
            except ResourceNotFoundError:
                return

        try:
            walk(base, "")
        except ResourceNotFoundError:
            return []
        return results

    async def close(self) -> None:
        service = self._service
        if service is not None:
            await asyncio.to_thread(service.close)
        self._service = None
        self._share = None
