from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from threading import RLock

from sqlalchemy.orm import Session, sessionmaker

from app.database.engine_maker.sync_engine import get_sync_engine

_lock = RLock()
_factory: sessionmaker[Session] | None = None


def get_sync_sessionmaker() -> sessionmaker[Session]:
    global _factory
    with _lock:
        if _factory is None:
            _factory = sessionmaker(
                bind=get_sync_engine(),
                class_=Session,
                expire_on_commit=False,
                autoflush=False,
            )
        return _factory


@contextmanager
def sync_session() -> Iterator[Session]:
    session = get_sync_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_sync_sessionmaker() -> None:
    global _factory
    with _lock:
        _factory = None
