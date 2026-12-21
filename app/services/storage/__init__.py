"""Provider-neutral storage services.

Import :class:`StorageAPI` from `storage_api` after startup configuration is loaded.
"""

from app.services.storage.storage_api import StorageAPI, create_storage_api

__all__ = ["StorageAPI", "create_storage_api"]
