from __future__ import annotations

from threading import RLock

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.engine_maker.async_engine import get_async_engine

_lock = RLock()
_factory: async_sessionmaker[AsyncSession] | None = None


def get_async_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _factory
    with _lock:
        if _factory is None:
            _factory = async_sessionmaker(
                bind=get_async_engine(),
                class_=AsyncSession,
                expire_on_commit=False,
                autoflush=False,
            )
        return _factory


def reset_async_sessionmaker() -> None:
    global _factory
    with _lock:
        _factory = None
