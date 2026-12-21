"""AWS S3 adapter. Uses the standard AWS credential chain when keys are omitted."""

from app.config import AWSS3StorageConfig
from app.services.storage.s3_compatible import S3CompatibleStorage


class AWSS3Storage(S3CompatibleStorage):
    def __init__(self, config: AWSS3StorageConfig) -> None:
        super().__init__(config, provider_name="AWS S3")
