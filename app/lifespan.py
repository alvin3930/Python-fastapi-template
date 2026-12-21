from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import delete, text
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.database.engine_maker.async_engine import dispose_async_engine, get_async_engine
from app.database.engine_maker.sync_engine import dispose_sync_engine
from app.database.entities.auth_session import AuthSession
from app.database.entities.auth_token import AuthToken
from app.database.entities.email_outbox import EmailOutbox
from app.database.session_maker.async_session import (
    get_async_sessionmaker,
    reset_async_sessionmaker,
)
from app.database.session_maker.sync_session import reset_sync_sessionmaker
from app.services.email.outbox_worker import deliver_email_outbox_batch
from app.services.storage.storage_api import create_storage_api
from app.services.runtime.memory_store import memory_store
from app.services.runtime.task_registry import AsyncTaskRegistry
from utils.logger import custom_print, log_event
from utils.logger.logger import configure_logging


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings)
    # Starlette/FastAPI dispatch synchronous endpoints and dependencies through
    # AnyIO's worker pool; cap it explicitly rather than inheriting the default 40.
    from anyio import to_thread

    to_thread.current_default_thread_limiter().total_tokens = settings.thread_pool_max_workers
    log_event("application.startup.begin", tag="LIFESPAN")
    settings.shutdown_snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_sqlite_parent(settings.database_url.reveal())
    _ensure_sqlite_parent(settings.sync_database_url.reveal())

    if settings.shutdown_snapshot_enabled:
        try:
            restored = memory_store.restore(settings.shutdown_snapshot_path)
            custom_print(f"restored {restored} memory-store entries", tag="MEMORY")
        except (OSError, ValueError) as exc:
            custom_print(f"memory snapshot restore skipped: {exc!r}", level="WARNING", tag="MEMORY")

    if settings.db_validate_on_startup:
        async with get_async_engine().connect() as connection:
            await connection.execute(text("SELECT 1"))

    registry = AsyncTaskRegistry()
    storage_api = create_storage_api(settings.storage) if settings.storage.enabled else None
    app.state.storage = storage_api
    registry.add_periodic(
        "memory-prune",
        _prune_memory,
        interval_seconds=settings.memory_prune_interval_seconds,
        run_immediately=True,
    )
    registry.add_periodic(
        "auth-state-prune",
        _prune_auth_state,
        interval_seconds=settings.auth_state_prune_interval_seconds,
    )
    if settings.smtp_host:
        registry.add_periodic(
            "email-outbox-delivery",
            lambda: deliver_email_outbox_batch(settings),
            interval_seconds=settings.email_outbox_poll_interval_seconds,
            run_immediately=True,
        )
    if storage_api is not None:
        for backup_job in settings.storage.backup_jobs:
            async def run_storage_backup(job_name: str = backup_job.name) -> None:
                report = await storage_api.run_backup_job(job_name)
                log_event(
                    "storage.backup.completed",
                    tag="STORAGE",
                    attributes={
                        "job": job_name,
                        "objects_discovered": report.objects_discovered,
                        "uploads_succeeded": report.uploads_succeeded,
                        "failure_count": len(report.failures),
                    },
                )

            registry.add_periodic(
                f"storage-backup:{backup_job.name}",
                run_storage_backup,
                interval_seconds=backup_job.interval_seconds,
                run_immediately=False,
            )

    app.state.task_registry = registry
    app.state.memory_store = memory_store
    log_event("application.startup.complete", tag="LIFESPAN")

    try:
        yield
    finally:
        log_event("application.shutdown.begin", tag="LIFESPAN")
        await registry.close(timeout_seconds=min(5.0, settings.shutdown_timeout_seconds))
        if storage_api is not None:
            try:
                await storage_api.close()
            except Exception as exc:
                custom_print(
                    f"storage shutdown encountered an error: {type(exc).__name__}",
                    level="ERROR",
                    tag="STORAGE",
                )
        if settings.shutdown_snapshot_enabled:
            try:
                saved = memory_store.checkpoint(settings.shutdown_snapshot_path)
                custom_print(f"checkpointed {saved} memory-store entries", tag="MEMORY")
            except OSError as exc:
                custom_print(f"memory checkpoint failed: {exc!r}", level="ERROR", tag="MEMORY")
        reset_async_sessionmaker()
        reset_sync_sessionmaker()
        await dispose_async_engine()
        await asyncio.to_thread(dispose_sync_engine)
        log_event("application.shutdown.complete", tag="LIFESPAN")


async def _prune_memory() -> None:
    removed = memory_store.prune_expired()
    if removed:
        log_event("memory.expired.pruned", tag="MEMORY", attributes={"count": removed})


def _ensure_sqlite_parent(url: str) -> None:
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and parsed.database not in {None, "", ":memory:"}:
        from pathlib import Path

        Path(parsed.database).expanduser().parent.mkdir(parents=True, exist_ok=True)


async def _prune_auth_state() -> None:
    """Bound database growth while retaining expired refresh-token families briefly.

    Revoked refresh rows remain available until expiration plus one day so reuse of a
    stolen rotated token can still revoke the session family.
    """
    now = datetime.now(UTC)
    async with get_async_sessionmaker()() as session:
        await session.execute(
            delete(AuthSession).where(AuthSession.expires_at < now - timedelta(days=1))
        )
        await session.execute(
            delete(AuthToken).where(
                (AuthToken.expires_at < now)
                | (AuthToken.used_at.is_not(None) & (AuthToken.used_at < now - timedelta(days=1)))
            )
        )
        await session.execute(
            delete(EmailOutbox).where(
                EmailOutbox.status.in_(("sent", "failed")),
                EmailOutbox.updated_at < now - timedelta(days=30),
            )
        )
        await session.commit()
