"""Google Cloud Storage adapter using the synchronous client in worker threads."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import GCPStorageConfig
from app.services.storage.interfaces import StorageObject
from app.services.storage.keys import join_key, normalize_key, strip_prefix


class GCPStorage:
    def __init__(self, config: GCPStorageConfig) -> None:
        self._config = config
        self._client_instance: Any | None = None
        self._bucket: Any | None = None

    def _bucket_client(self) -> Any:
        if self._bucket is None:
            try:
                from google.cloud import storage
            except ImportError as exc:
                raise RuntimeError(
                    "Google Cloud Storage requires the optional google-cloud-storage dependency"
                ) from exc
            if self._config.credentials_json:
                from google.oauth2 import service_account

                credentials = service_account.Credentials.from_service_account_info(
                    json.loads(self._config.credentials_json.reveal())
                )
                self._client_instance = storage.Client(
                    project=self._config.project, credentials=credentials
                )
            elif self._config.credentials_file:
                self._client_instance = storage.Client.from_service_account_json(
                    str(self._config.credentials_file), project=self._config.project
                )
            else:
                self._client_instance = storage.Client(project=self._config.project)
            self._bucket = self._client_instance.bucket(self._config.bucket)
        return self._bucket

    def _key(self, key: str) -> str:
        return join_key(self._config.prefix, key)

    async def upload_file(
        self, source: Path, key: str, *, content_type: str | None = None
    ) -> None:
        await asyncio.to_thread(self._upload, source, key, content_type)

    def _upload(self, source: Path, key: str, content_type: str | None) -> None:
        if not source.is_file():
            raise FileNotFoundError(source)
        blob = self._bucket_client().blob(self._key(key))
        blob.upload_from_filename(str(source), content_type=content_type)

    async def download_file(self, key: str, destination: Path) -> None:
        await asyncio.to_thread(self._download, key, destination)

    def _download(self, key: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._bucket_client().blob(self._key(key)).download_to_filename(str(destination))

    async def delete_file(self, key: str) -> None:
        await asyncio.to_thread(
            self._bucket_client().blob(self._key(key)).delete
        )

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(
            self._bucket_client().blob(self._key(key)).exists
        )

    async def list_objects(self, prefix: str = "") -> list[StorageObject]:
        return await asyncio.to_thread(self._list, prefix)

    def _list(self, prefix: str) -> list[StorageObject]:
        requested_prefix = normalize_key(prefix, allow_empty=True)
        full_prefix = join_key(self._config.prefix, requested_prefix, allow_empty_key=True)
        results: list[StorageObject] = []
        for blob in self._bucket_client().list_blobs(prefix=full_prefix):
            key = strip_prefix(blob.name, self._config.prefix)
            if key is None or not key:
                continue
            if requested_prefix and not (
                key == requested_prefix or key.startswith(f"{requested_prefix}/")
            ):
                continue
            modified = getattr(blob, "updated", None)
            results.append(
                StorageObject(
                    key=key,
                    size=int(getattr(blob, "size", 0) or 0),
                    content_type=getattr(blob, "content_type", None),
                    modified_at=modified if isinstance(modified, datetime) else None,
                )
            )
        return results

    async def close(self) -> None:
        client = self._client_instance
        if client is not None:
            await asyncio.to_thread(client.close)
        self._client_instance = None
        self._bucket = None
