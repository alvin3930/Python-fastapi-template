"""Small, immutable, environment-only application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Final


class SecretValue:
    """A tiny secret wrapper that prevents accidental disclosure in repr/logging."""

    __slots__ = ("__value",)

    def __init__(self, value: str) -> None:
        self.__value = value

    def reveal(self) -> str:
        return self.__value

    def __repr__(self) -> str:
        return "SecretValue('********')"

    __str__ = __repr__


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value, got {raw!r}")


def _int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    value = default if raw is None else int(raw.strip())
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    value = default if raw is None else float(raw.strip())
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _csv(name: str, default: str = "") -> tuple[str, ...]:
    raw = _env(name, default)
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True, slots=True)
class Settings:
    environment: str
    app_name: str
    app_version: str
    debug: bool
    docs_enabled: bool
    require_free_threading: bool
    host: str
    port: int
    api_prefix: str
    startup_timeout_seconds: float
    shutdown_timeout_seconds: float
    shutdown_force_exit_on_timeout: bool
    shutdown_snapshot_enabled: bool
    shutdown_snapshot_path: Path
    database_url: SecretValue = field(repr=False)
    sync_database_url: SecretValue = field(repr=False)
    db_echo: bool
    db_pool_size: int
    db_max_overflow: int
    db_pool_timeout: float
    db_pool_recycle: int
    db_validate_on_startup: bool
    cors_allowed_origins: tuple[str, ...]
    cors_allow_credentials: bool
    allowed_hosts: tuple[str, ...]
    proxy_headers: bool
    forwarded_allow_ips: str
    server_header: bool
    date_header: bool
    max_concurrent_connections: int
    backlog: int
    keep_alive_timeout: int
    log_level: str
    log_to_console: bool
    log_to_file: bool
    log_dir: Path
    log_file_name: str
    log_file_max_bytes: int
    log_file_backup_count: int
    log_colors: bool
    log_trace_default: bool
    log_events_enabled: bool
    log_events_dir: Path
    log_event_queue_size: int
    log_event_flush_interval: float
    memory_prune_interval_seconds: float
    thread_pool_max_workers: int

    @classmethod
    def from_environment(cls) -> "Settings":
        prefix = _env("API_PREFIX", "/api").rstrip("/") or "/api"
        if not prefix.startswith("/"):
            raise ValueError("API_PREFIX must start with '/'")

        level = _env("LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")

        sync_url = _env("SYNC_DATABASE_URL", "sqlite:///./var/app.db")
        log_file_name = _env("LOG_FILE_NAME", "application.log")
        if Path(log_file_name).name != log_file_name or log_file_name in {".", ".."}:
            raise ValueError("LOG_FILE_NAME must be a file name, not a path")
        port = _int("PORT", 8000, minimum=1)
        if port > 65535:
            raise ValueError("PORT must be <= 65535")
        return cls(
            environment=_env("APP_ENV", "development"),
            app_name=_env("APP_NAME", "FastAPI Kernel"),
            app_version=_env("APP_VERSION", "0.1.0"),
            debug=_bool("DEBUG", False),
            docs_enabled=_bool("DOCS_ENABLED", True),
            require_free_threading=_bool("REQUIRE_FREE_THREADING", True),
            host=_env("HOST", "127.0.0.1"),
            port=port,
            api_prefix=prefix,
            startup_timeout_seconds=_float("STARTUP_TIMEOUT_SECONDS", 30.0, minimum=1.0),
            shutdown_timeout_seconds=_float("SHUTDOWN_TIMEOUT_SECONDS", 10.0, minimum=1.0),
            shutdown_force_exit_on_timeout=_bool("SHUTDOWN_FORCE_EXIT_ON_TIMEOUT", True),
            shutdown_snapshot_enabled=_bool("SHUTDOWN_SNAPSHOT_ENABLED", True),
            shutdown_snapshot_path=Path(_env("SHUTDOWN_SNAPSHOT_PATH", "./var/memory-snapshot.json")),
            database_url=SecretValue(_env("DATABASE_URL", "sqlite+aiosqlite:///./var/app.db")),
            sync_database_url=SecretValue(sync_url),
            db_echo=_bool("DB_ECHO", False),
            db_pool_size=_int("DB_POOL_SIZE", 5, minimum=1),
            db_max_overflow=_int("DB_MAX_OVERFLOW", 10, minimum=0),
            db_pool_timeout=_float("DB_POOL_TIMEOUT", 30.0, minimum=1.0),
            db_pool_recycle=_int("DB_POOL_RECYCLE", 1800, minimum=0),
            db_validate_on_startup=_bool("DB_VALIDATE_ON_STARTUP", False),
            cors_allowed_origins=_csv("CORS_ALLOWED_ORIGINS", "http://localhost:5173"),
            cors_allow_credentials=_bool("CORS_ALLOW_CREDENTIALS", True),
            allowed_hosts=_csv("ALLOWED_HOSTS", "localhost,127.0.0.1"),
            proxy_headers=_bool("PROXY_HEADERS", True),
            forwarded_allow_ips=_env("FORWARDED_ALLOW_IPS", "127.0.0.1,::1"),
            server_header=_bool("SERVER_HEADER", False),
            date_header=_bool("DATE_HEADER", True),
            max_concurrent_connections=_int("MAX_CONCURRENT_CONNECTIONS", 1000, minimum=1),
            backlog=_int("BACKLOG", 2048, minimum=1),
            keep_alive_timeout=_int("KEEP_ALIVE_TIMEOUT", 5, minimum=1),
            log_level=level,
            log_to_console=_bool("LOG_TO_CONSOLE", True),
            log_to_file=_bool("LOG_TO_FILE", False),
            log_dir=Path(_env("LOG_DIR", "./logs")),
            log_file_name=log_file_name,
            log_file_max_bytes=_int("LOG_FILE_MAX_BYTES", 10_485_760, minimum=1024),
            log_file_backup_count=_int("LOG_FILE_BACKUP_COUNT", 5, minimum=0),
            log_colors=_bool("LOG_COLORS", True),
            log_trace_default=_bool("LOG_TRACE_DEFAULT", True),
            log_events_enabled=_bool("LOG_EVENTS_ENABLED", True),
            log_events_dir=Path(_env("LOG_EVENTS_DIR", "./logs/events")),
            log_event_queue_size=_int("LOG_EVENT_QUEUE_SIZE", 8192, minimum=64),
            log_event_flush_interval=_float("LOG_EVENT_FLUSH_INTERVAL", 1.0, minimum=0.1),
            memory_prune_interval_seconds=_float("MEMORY_PRUNE_INTERVAL_SECONDS", 30.0, minimum=1.0),
            thread_pool_max_workers=_int("THREAD_POOL_MAX_WORKERS", 4, minimum=1),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load once; callers receive the same frozen settings object."""
    return Settings.from_environment()


__all__: Final = ["Settings", "SecretValue", "get_settings"]
