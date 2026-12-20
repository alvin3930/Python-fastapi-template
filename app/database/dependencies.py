from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session_maker.async_session import get_async_sessionmaker


async def get_async_db_session() -> AsyncIterator[AsyncSession]:
    """One AsyncSession per request/dependency invocation; never share it across tasks."""
    session = get_async_sessionmaker()()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
