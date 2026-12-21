from __future__ import annotations

from threading import RLock

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import create_async_engine as sqlalchemy_create_async_engine

from app.config import Settings, get_settings

_lock = RLock()
_engine: AsyncEngine | None = None


def create_async_engine(settings: Settings | None = None) -> AsyncEngine:
    """Create an async engine. The caller owns its lifecycle."""
    config = settings or get_settings()
    url = make_url(config.database_url.reveal())
    pool_options = {}
    if not (url.get_backend_name() == "sqlite" and url.database in {None, "", ":memory:"}):
        pool_options = {
            "pool_size": config.db_pool_size,
            "max_overflow": config.db_max_overflow,
            "pool_timeout": config.db_pool_timeout,
            "pool_recycle": config.db_pool_recycle,
        }
    return sqlalchemy_create_async_engine(
        url, echo=config.db_echo, pool_pre_ping=True, **pool_options
    )


def get_async_engine(settings: Settings | None = None) -> AsyncEngine:
    """Return the process-wide async engine (one application event loop)."""
    global _engine
    with _lock:
        if _engine is None:
            _engine = create_async_engine(settings)
        return _engine


async def dispose_async_engine() -> None:
    global _engine
    with _lock:
        engine = _engine
        _engine = None
    if engine is not None:
        await engine.dispose()
