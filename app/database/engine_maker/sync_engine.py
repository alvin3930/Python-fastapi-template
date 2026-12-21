from __future__ import annotations

from threading import RLock

from sqlalchemy import Engine
from sqlalchemy import create_engine as sqlalchemy_create_engine
from sqlalchemy.engine import make_url

from app.config import Settings, get_settings

_lock = RLock()
_engine: Engine | None = None


def create_sync_engine(settings: Settings | None = None) -> Engine:
    """Create a sync engine. A suitable DB-API driver must be installed."""
    config = settings or get_settings()
    url = make_url(config.sync_database_url.reveal())
    pool_options = {}
    if not (url.get_backend_name() == "sqlite" and url.database in {None, "", ":memory:"}):
        pool_options = {
            "pool_size": config.db_pool_size,
            "max_overflow": config.db_max_overflow,
            "pool_timeout": config.db_pool_timeout,
            "pool_recycle": config.db_pool_recycle,
        }
    return sqlalchemy_create_engine(url, echo=config.db_echo, pool_pre_ping=True, **pool_options)


def get_sync_engine(settings: Settings | None = None) -> Engine:
    global _engine
    with _lock:
        if _engine is None:
            _engine = create_sync_engine(settings)
        return _engine


def dispose_sync_engine() -> None:
    global _engine
    with _lock:
        engine = _engine
        _engine = None
    if engine is not None:
        engine.dispose()
