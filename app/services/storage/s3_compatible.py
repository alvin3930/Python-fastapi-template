"""Shared S3-compatible transport used by AWS and Supabase adapters."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from app.services.storage.interfaces import StorageObject
from app.services.storage.keys import join_key, normalize_key, strip_prefix


class S3CompatibleStorage:
    def __init__(self, config: Any, *, provider_name: str) -> None:
        self._config = config
        self._provider_name = provider_name
        self._client_instance: Any | None = None

    def _client(self) -> Any:
        if self._client_instance is None:
            try:
                import boto3
                from botocore.config import Config as BotoConfig
            except ImportError as exc:
                raise RuntimeError(
                    f"{self._provider_name} storage requires its optional boto3 dependency"
                ) from exc
            kwargs: dict[str, Any] = {
                "region_name": self._config.region,
                "config": BotoConfig(
                    s3={"addressing_style": self._config.addressing_style}
                ),
            }
            if self._config.endpoint_url:
                kwargs["endpoint_url"] = self._config.endpoint_url
            if self._config.access_key_id:
                kwargs["aws_access_key_id"] = self._config.access_key_id.reveal()
            if self._config.secret_access_key:
                kwargs["aws_secret_access_key"] = self._config.secret_access_key.reveal()
            if self._config.session_token:
                kwargs["aws_session_token"] = self._config.session_token.reveal()
            self._client_instance = boto3.client("s3", **kwargs)
        return self._client_instance

    def _key(self, key: str) -> str:
        return join_key(self._config.prefix, key)

    async def upload_file(
        self, source: Path, key: str, *, content_type: str | None = None
    ) -> None:
        await asyncio.to_thread(self._upload, source, key, content_type)

    def _upload(self, source: Path, key: str, content_type: str | None) -> None:
        if not source.is_file():
            raise FileNotFoundError(source)
        extra_args = {"ContentType": content_type} if content_type else None
        kwargs = {"ExtraArgs": extra_args} if extra_args else {}
        self._client().upload_file(
            str(source), self._config.bucket, self._key(key), **kwargs
        )

    async def download_file(self, key: str, destination: Path) -> None:
        await asyncio.to_thread(self._download, key, destination)

    def _download(self, key: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._client().download_file(
            self._config.bucket, self._key(key), str(destination)
        )

    async def delete_file(self, key: str) -> None:
        await asyncio.to_thread(
            self._client().delete_object,
            Bucket=self._config.bucket,
            Key=self._key(key),
        )

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._exists, key)

    def _exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self._client().head_object(Bucket=self._config.bucket, Key=self._key(key))
            return True
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise

    async def list_objects(self, prefix: str = "") -> list[StorageObject]:
        return await asyncio.to_thread(self._list, prefix)

    def _list(self, prefix: str) -> list[StorageObject]:
        requested_prefix = normalize_key(prefix, allow_empty=True)
        full_prefix = join_key(self._config.prefix, requested_prefix, allow_empty_key=True)
        paginator = self._client().get_paginator("list_objects_v2")
        results: list[StorageObject] = []
        for page in paginator.paginate(
            Bucket=self._config.bucket, Prefix=full_prefix
        ):
            for item in page.get("Contents", []):
                key = strip_prefix(item["Key"], self._config.prefix)
                if key is None or not key:
                    continue
                if requested_prefix and not (
                    key == requested_prefix or key.startswith(f"{requested_prefix}/")
                ):
                    continue
                modified = item.get("LastModified")
                results.append(
                    StorageObject(
                        key=key,
                        size=int(item.get("Size", 0)),
                        modified_at=modified if isinstance(modified, datetime) else None,
                    )
                )
        return results

    async def close(self) -> None:
        client = self._client_instance
        if client is not None:
            await asyncio.to_thread(client.close)
            self._client_instance = None
