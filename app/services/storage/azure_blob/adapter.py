"""Azure Blob Storage adapter using the synchronous SDK in worker threads."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import AzureBlobStorageConfig
from app.services.storage.interfaces import StorageObject
from app.services.storage.keys import join_key, normalize_key, strip_prefix


class AzureBlobStorage:
    def __init__(self, config: AzureBlobStorageConfig) -> None:
        self._config = config
        self._service: Any | None = None
        self._container: Any | None = None

    def _container_client(self) -> Any:
        if self._container is None:
            try:
                from azure.storage.blob import BlobServiceClient
            except ImportError as exc:
                raise RuntimeError(
                    "Azure Blob Storage requires the optional azure-storage-blob dependency"
                ) from exc
            if self._config.connection_string:
                self._service = BlobServiceClient.from_connection_string(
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
                self._service = BlobServiceClient(
                    account_url=self._config.account_url, credential=credential
                )
            self._container = self._service.get_container_client(
                self._config.container_name
            )
            if self._config.create_container_if_missing:
                from azure.core.exceptions import ResourceExistsError

                try:
                    self._container.create_container()
                except ResourceExistsError:
                    pass
        return self._container

    def _key(self, key: str) -> str:
        return join_key(self._config.prefix, key)

    async def upload_file(
        self, source: Path, key: str, *, content_type: str | None = None
    ) -> None:
        await asyncio.to_thread(self._upload, source, key, content_type)

    def _upload(self, source: Path, key: str, content_type: str | None) -> None:
        if not source.is_file():
            raise FileNotFoundError(source)
        kwargs: dict[str, Any] = {"overwrite": True}
        if content_type:
            from azure.storage.blob import ContentSettings

            kwargs["content_settings"] = ContentSettings(content_type=content_type)
        with source.open("rb") as data:
            self._container_client().upload_blob(
                name=self._key(key), data=data, **kwargs
            )

    async def download_file(self, key: str, destination: Path) -> None:
        await asyncio.to_thread(self._download, key, destination)

    def _download(self, key: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        downloader = self._container_client().download_blob(self._key(key))
        with destination.open("wb") as handle:
            downloader.readinto(handle)

    async def delete_file(self, key: str) -> None:
        await asyncio.to_thread(
            self._container_client().delete_blob, self._key(key), delete_snapshots="include"
        )

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(
            self._container_client().get_blob_client(self._key(key)).exists
        )

    async def list_objects(self, prefix: str = "") -> list[StorageObject]:
        return await asyncio.to_thread(self._list, prefix)

    def _list(self, prefix: str) -> list[StorageObject]:
        requested_prefix = normalize_key(prefix, allow_empty=True)
        full_prefix = join_key(self._config.prefix, requested_prefix, allow_empty_key=True)
        results: list[StorageObject] = []
        for item in self._container_client().list_blobs(name_starts_with=full_prefix):
            key = strip_prefix(item.name, self._config.prefix)
            if key is None or not key:
                continue
            if requested_prefix and not (
                key == requested_prefix or key.startswith(f"{requested_prefix}/")
            ):
                continue
            modified = getattr(item, "last_modified", None)
            properties = getattr(item, "content_settings", None)
            results.append(
                StorageObject(
                    key=key,
                    size=int(getattr(item, "size", 0) or 0),
                    content_type=getattr(properties, "content_type", None),
                    modified_at=modified if isinstance(modified, datetime) else None,
                )
            )
        return results

    async def close(self) -> None:
        service = self._service
        if service is not None:
            await asyncio.to_thread(service.close)
        self._service = None
        self._container = None
