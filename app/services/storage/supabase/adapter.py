"""Supabase Storage adapter using its S3-compatible endpoint and credentials."""

from app.config import SupabaseStorageConfig
from app.services.storage.s3_compatible import S3CompatibleStorage


class SupabaseStorage(S3CompatibleStorage):
    def __init__(self, config: SupabaseStorageConfig) -> None:
        super().__init__(config, provider_name="Supabase S3")
