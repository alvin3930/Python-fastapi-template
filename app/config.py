"""Immutable, validated application settings loaded once at process startup."""

from __future__ import annotations

import base64
import binascii
import ipaddress
import math
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

# .env is a development convenience only. Production must inject APP_ENV and
# secrets through the deployment environment/secret manager. Inspect APP_ENV in
# the file before loading any of its values so an APP_ENV=production file is not
# treated as a safe development dotenv source.
if Path(".env").is_file():
    from dotenv import dotenv_values, load_dotenv

    _process_environment = os.environ.get("APP_ENV")
    _file_environment = dotenv_values(".env").get("APP_ENV")
    _dotenv_environment = (
        (_process_environment or _file_environment or "development").strip().lower()
    )
    if _dotenv_environment in {"development", "test"}:
        load_dotenv(override=False)
    elif _process_environment is None:
        # Do not silently downgrade a deployment .env file to development settings.
        raise RuntimeError(
            ".env declares staging/production but APP_ENV is not injected into the process. "
            "Inject deployment configuration through the process environment/secret manager."
        )


class SecretValue:
    """Secret wrapper that avoids accidental exposure through repr/str."""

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


def _secret_env(name: str, default: str) -> str:
    """Return a secret verbatim; do not silently trim key/password bytes."""
    return os.environ.get(name, default)


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    value = default if raw is None else int(raw.strip())
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    value = default if raw is None else float(raw.strip())
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be a finite number >= {minimum}")
    return value


def _csv(name: str, default: str = "") -> tuple[str, ...]:
    raw = _env(name, default)
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True, slots=True)
class Settings:
    # Application and runtime.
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

    # Database.
    database_url: SecretValue = field(repr=False)
    sync_database_url: SecretValue = field(repr=False)
    db_echo: bool
    db_pool_size: int
    db_max_overflow: int
    db_pool_timeout: float
    db_pool_recycle: int
    db_validate_on_startup: bool

    # HTTP boundary.
    cors_allowed_origins: tuple[str, ...]
    cors_allow_credentials: bool
    allowed_hosts: tuple[str, ...]
    proxy_headers: bool
    forwarded_allow_ips: str
    server_header: bool
    date_header: bool
    max_concurrent_connections: int
    max_request_body_bytes: int
    backlog: int
    keep_alive_timeout: int

    # Logging and in-process task runtime.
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

    # Authentication cryptographic policy.
    jwt_secret_key: SecretValue = field(repr=False)
    csrf_secret_key: SecretValue = field(repr=False)
    jwt_issuer: str
    jwt_audience: str
    access_token_ttl_seconds: int
    refresh_token_ttl_seconds: int
    csrf_token_ttl_seconds: int
    require_email_verification: bool
    email_verification_ttl_seconds: int
    password_reset_ttl_seconds: int
    auth_cookie_access_name: str
    auth_cookie_refresh_name: str
    auth_cookie_csrf_name: str
    auth_cookie_secure: bool
    auth_cookie_samesite: str
    auth_cookie_domain: str | None
    auth_return_bearer_tokens: bool
    auth_frontend_base_url: str
    auth_login_limit: int
    auth_login_window_seconds: int
    auth_registration_limit: int
    auth_registration_window_seconds: int
    auth_recovery_limit: int
    auth_recovery_window_seconds: int
    auth_rate_limit_store_size: int
    auth_state_prune_interval_seconds: int

    # SMTP transport. No third-party mail provider is required.
    smtp_host: str
    smtp_port: int
    smtp_username: str
    smtp_password: SecretValue = field(repr=False)
    smtp_from_email: str
    smtp_from_name: str
    smtp_starttls: bool
    smtp_use_ssl: bool
    smtp_timeout_seconds: float
    email_outbox_encryption_key: SecretValue = field(repr=False)
    email_outbox_poll_interval_seconds: float

    @classmethod
    def from_environment(cls) -> Settings:
        environment = _env("APP_ENV", "development").lower()
        if environment not in {"development", "test", "staging", "production"}:
            raise ValueError("APP_ENV must be development, test, staging, or production")

        prefix = _env("API_PREFIX", "/api").rstrip("/") or "/api"
        if not prefix.startswith("/") or ".." in prefix.split("/"):
            raise ValueError("API_PREFIX must be an absolute URL path")
        level = _env("LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")

        database_url_value = _secret_env("DATABASE_URL", "sqlite+aiosqlite:///./var/app.db")
        sync_url = _env("SYNC_DATABASE_URL", "sqlite:///./var/app.db")
        log_file_name = _env("LOG_FILE_NAME", "application.log")
        if Path(log_file_name).name != log_file_name or log_file_name in {".", ".."}:
            raise ValueError("LOG_FILE_NAME must be a file name, not a path")
        port = _int("PORT", 8000, minimum=1)
        if port > 65535:
            raise ValueError("PORT must be <= 65535")

        cookie_secure = _bool("AUTH_COOKIE_SECURE", environment in {"staging", "production"})
        frontend_base_url = _env("AUTH_FRONTEND_BASE_URL", "http://localhost:5173").rstrip("/")
        frontend_parts = urlsplit(frontend_base_url)
        if (
            frontend_parts.scheme not in {"http", "https"}
            or not frontend_parts.hostname
            or frontend_parts.username is not None
            or frontend_parts.password is not None
            or frontend_parts.query
            or frontend_parts.fragment
        ):
            raise ValueError(
                "AUTH_FRONTEND_BASE_URL must be an absolute http(s) URL without credentials/query/fragment"
            )
        cookie_samesite = _env("AUTH_COOKIE_SAMESITE", "strict").lower()
        if cookie_samesite not in {"strict", "lax", "none"}:
            raise ValueError("AUTH_COOKIE_SAMESITE must be strict, lax, or none")
        if cookie_samesite == "none" and not cookie_secure:
            raise ValueError("AUTH_COOKIE_SAMESITE=none requires AUTH_COOKIE_SECURE=true")
        cookie_domain = _env("AUTH_COOKIE_DOMAIN", "") or None
        if cookie_domain and not re.fullmatch(
            r"\.?[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", cookie_domain
        ):
            raise ValueError(
                "AUTH_COOKIE_DOMAIN must be a DNS domain without scheme, port, or path"
            )
        cors_origins = _csv("CORS_ALLOWED_ORIGINS", "http://localhost:5173")
        cors_credentials = _bool("CORS_ALLOW_CREDENTIALS", True)
        if cors_credentials and "*" in cors_origins:
            raise ValueError("CORS_ALLOWED_ORIGINS cannot contain '*' with credentials enabled")
        for origin in cors_origins:
            parsed_origin = urlsplit(origin)
            if (
                parsed_origin.scheme not in {"http", "https"}
                or not parsed_origin.hostname
                or parsed_origin.username is not None
                or parsed_origin.password is not None
                or parsed_origin.path not in {"", "/"}
                or parsed_origin.query
                or parsed_origin.fragment
            ):
                raise ValueError(
                    "CORS_ALLOWED_ORIGINS entries must be scheme+host origins without credentials/paths"
                )
            try:
                if parsed_origin.port is not None and not 1 <= parsed_origin.port <= 65535:
                    raise ValueError("CORS origin port must be between 1 and 65535")
            except ValueError as exc:
                raise ValueError("CORS_ALLOWED_ORIGINS contains an invalid port") from exc

        jwt_secret = _secret_env(
            "JWT_SECRET_KEY", "development-only-jwt-secret-change-before-deployment-0123456789"
        )
        csrf_secret = _secret_env(
            "CSRF_SECRET_KEY", "development-only-csrf-secret-change-before-deployment-0123456789"
        )
        smtp_host = _env("SMTP_HOST", "")
        smtp_starttls = _bool("SMTP_STARTTLS", True)
        smtp_use_ssl = _bool("SMTP_USE_SSL", False)
        smtp_username = _env("SMTP_USERNAME", "")
        smtp_password = _secret_env("SMTP_PASSWORD", "")
        outbox_key = _secret_env(
            "EMAIL_OUTBOX_ENCRYPTION_KEY",
            "AYwXi-P37SiZrQ1qY4i8lJu3JAloodr27IWgSCM5QwQ=",
        )
        try:
            decoded_outbox_key = base64.b64decode(
                outbox_key.encode("ascii"), altchars=b"-_", validate=True
            )
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise ValueError("EMAIL_OUTBOX_ENCRYPTION_KEY must be a valid Fernet key") from exc
        if len(decoded_outbox_key) != 32 or len(outbox_key) != 44:
            raise ValueError("EMAIL_OUTBOX_ENCRYPTION_KEY must decode to exactly 32 bytes")
        if smtp_starttls and smtp_use_ssl:
            raise ValueError("Use either SMTP_STARTTLS or SMTP_USE_SSL, not both")
        if bool(smtp_username) != bool(smtp_password):
            raise ValueError("SMTP_USERNAME and SMTP_PASSWORD must be configured together")
        smtp_port = _int("SMTP_PORT", 587, minimum=1)
        if smtp_port > 65535:
            raise ValueError("SMTP_PORT must be <= 65535")
        require_email_verification = _bool("AUTH_REQUIRE_EMAIL_VERIFICATION", True)
        docs_enabled = _bool("DOCS_ENABLED", environment in {"development", "test"})
        ttl_limits = (
            ("ACCESS_TOKEN_TTL_SECONDS", _int("ACCESS_TOKEN_TTL_SECONDS", 600, minimum=60), 1800),
            (
                "REFRESH_TOKEN_TTL_SECONDS",
                _int("REFRESH_TOKEN_TTL_SECONDS", 2_592_000, minimum=3600),
                7_776_000,
            ),
            (
                "CSRF_TOKEN_TTL_SECONDS",
                _int("CSRF_TOKEN_TTL_SECONDS", 86_400, minimum=300),
                604_800,
            ),
            (
                "EMAIL_VERIFICATION_TTL_SECONDS",
                _int("EMAIL_VERIFICATION_TTL_SECONDS", 86_400, minimum=300),
                604_800,
            ),
            (
                "PASSWORD_RESET_TTL_SECONDS",
                _int("PASSWORD_RESET_TTL_SECONDS", 1800, minimum=300),
                3600,
            ),
        )
        for name, ttl_value, maximum in ttl_limits:
            if ttl_value > maximum:
                raise ValueError(f"{name} must be <= {maximum}")
        cookie_names = (
            _env("AUTH_COOKIE_ACCESS_NAME", "access_token"),
            _env("AUTH_COOKIE_REFRESH_NAME", "refresh_token"),
            _env("AUTH_COOKIE_CSRF_NAME", "csrf_token"),
        )
        if len(set(cookie_names)) != 3 or any(
            not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name) for name in cookie_names
        ):
            raise ValueError(
                "Authentication cookie names must be three distinct valid cookie tokens"
            )
        smtp_from_email = _env("SMTP_FROM_EMAIL", "noreply@example.com")
        from email_validator import EmailNotValidError, validate_email

        try:
            smtp_from_email = validate_email(smtp_from_email, check_deliverability=False).normalized
        except EmailNotValidError as exc:
            raise ValueError("SMTP_FROM_EMAIL must be a valid email address") from exc
        smtp_from_name = _env("SMTP_FROM_NAME", "FastAPI Kernel")
        if len(smtp_from_name) > 200 or "\r" in smtp_from_name or "\n" in smtp_from_name:
            raise ValueError("SMTP_FROM_NAME must be <= 200 characters and contain no line breaks")

        deployment_environment = environment in {"staging", "production"}
        require_free_threading = _bool("REQUIRE_FREE_THREADING", deployment_environment)
        debug = _bool("DEBUG", False)
        db_echo = _bool("DB_ECHO", False)
        if deployment_environment:
            if not database_url_value.startswith(("postgresql+asyncpg://", "postgres+asyncpg://")):
                raise ValueError("Staging/production DATABASE_URL must use PostgreSQL with asyncpg")
            if not sync_url.startswith(("postgresql+pg8000://", "postgres+pg8000://")):
                raise ValueError(
                    "Staging/production SYNC_DATABASE_URL must use PostgreSQL with pg8000"
                )
            if not smtp_host:
                raise ValueError(
                    "SMTP_HOST is required in staging/production for verification and recovery mail"
                )
            if "EMAIL_OUTBOX_ENCRYPTION_KEY" not in os.environ:
                raise ValueError("Staging/production requires EMAIL_OUTBOX_ENCRYPTION_KEY")
            if (
                smtp_from_email.lower() == "noreply@example.com"
                or smtp_from_email.rpartition("@")[2].lower() == "example.com"
            ):
                raise ValueError("Staging/production requires a real SMTP_FROM_EMAIL address")
            if len(jwt_secret.encode()) < 64 or len(csrf_secret.encode()) < 64:
                raise ValueError(
                    "Staging/production JWT_SECRET_KEY and CSRF_SECRET_KEY must each be at least 64 bytes"
                )
            if jwt_secret == csrf_secret:
                raise ValueError("JWT_SECRET_KEY and CSRF_SECRET_KEY must be different")
            if debug:
                raise ValueError("Staging/production requires DEBUG=false")
            if not require_free_threading:
                raise ValueError("Staging/production requires REQUIRE_FREE_THREADING=true")
            if db_echo:
                raise ValueError("Staging/production requires DB_ECHO=false")
            if frontend_parts.scheme != "https":
                raise ValueError("Staging/production AUTH_FRONTEND_BASE_URL must use HTTPS")
            if not cookie_secure:
                raise ValueError("Staging/production requires AUTH_COOKIE_SECURE=true")
            if docs_enabled:
                raise ValueError("Staging/production requires DOCS_ENABLED=false")
            configured_hosts = _csv("ALLOWED_HOSTS", "")
            if not configured_hosts or "*" in configured_hosts:
                raise ValueError(
                    "Staging/production requires explicit ALLOWED_HOSTS without wildcards"
                )
            deployment_origins = _csv("CORS_ALLOWED_ORIGINS", "")
            if not deployment_origins or any(
                urlsplit(origin).scheme != "https" for origin in deployment_origins
            ):
                raise ValueError("Staging/production requires explicit HTTPS CORS_ALLOWED_ORIGINS")
            if not (smtp_starttls or smtp_use_ssl):
                raise ValueError("Staging/production SMTP must use STARTTLS or implicit TLS")
            if not require_email_verification:
                raise ValueError("Staging/production requires AUTH_REQUIRE_EMAIL_VERIFICATION=true")

        forwarded_allow_ips = _env("FORWARDED_ALLOW_IPS", "127.0.0.1,::1")
        if deployment_environment and _bool("PROXY_HEADERS", True):
            if forwarded_allow_ips.strip() == "*":
                raise ValueError("FORWARDED_ALLOW_IPS cannot be '*' in staging/production")
            try:
                for proxy in _csv("FORWARDED_ALLOW_IPS", "127.0.0.1,::1"):
                    ipaddress.ip_network(proxy, strict=False)
            except ValueError as exc:
                raise ValueError(
                    "FORWARDED_ALLOW_IPS must contain explicit IP addresses/CIDR ranges"
                ) from exc

        return cls(
            environment=environment,
            app_name=_env("APP_NAME", "FastAPI Kernel"),
            app_version=_env("APP_VERSION", "0.2.0"),
            debug=debug,
            docs_enabled=docs_enabled,
            require_free_threading=require_free_threading,
            host=_env("HOST", "127.0.0.1"),
            port=port,
            api_prefix=prefix,
            startup_timeout_seconds=_float("STARTUP_TIMEOUT_SECONDS", 30.0, minimum=1.0),
            shutdown_timeout_seconds=_float("SHUTDOWN_TIMEOUT_SECONDS", 10.0, minimum=1.0),
            shutdown_force_exit_on_timeout=_bool("SHUTDOWN_FORCE_EXIT_ON_TIMEOUT", True),
            shutdown_snapshot_enabled=_bool("SHUTDOWN_SNAPSHOT_ENABLED", True),
            shutdown_snapshot_path=Path(
                _env("SHUTDOWN_SNAPSHOT_PATH", "./var/memory-snapshot.json")
            ),
            database_url=SecretValue(database_url_value),
            sync_database_url=SecretValue(sync_url),
            db_echo=db_echo,
            db_pool_size=_int("DB_POOL_SIZE", 5, minimum=1),
            db_max_overflow=_int("DB_MAX_OVERFLOW", 10, minimum=0),
            db_pool_timeout=_float("DB_POOL_TIMEOUT", 30.0, minimum=1.0),
            db_pool_recycle=_int("DB_POOL_RECYCLE", 1800, minimum=0),
            db_validate_on_startup=_bool("DB_VALIDATE_ON_STARTUP", True),
            cors_allowed_origins=cors_origins,
            cors_allow_credentials=cors_credentials,
            allowed_hosts=_csv("ALLOWED_HOSTS", "localhost,127.0.0.1"),
            proxy_headers=_bool("PROXY_HEADERS", True),
            forwarded_allow_ips=forwarded_allow_ips,
            server_header=_bool("SERVER_HEADER", False),
            date_header=_bool("DATE_HEADER", True),
            max_concurrent_connections=_int("MAX_CONCURRENT_CONNECTIONS", 1000, minimum=1),
            max_request_body_bytes=_int("MAX_REQUEST_BODY_BYTES", 2_097_152, minimum=1024),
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
            memory_prune_interval_seconds=_float(
                "MEMORY_PRUNE_INTERVAL_SECONDS", 30.0, minimum=1.0
            ),
            thread_pool_max_workers=_int("THREAD_POOL_MAX_WORKERS", 4, minimum=1),
            jwt_secret_key=SecretValue(jwt_secret),
            csrf_secret_key=SecretValue(csrf_secret),
            jwt_issuer=_env("JWT_ISSUER", "fastapi-kernel"),
            jwt_audience=_env("JWT_AUDIENCE", "fastapi-kernel-api"),
            access_token_ttl_seconds=ttl_limits[0][1],
            refresh_token_ttl_seconds=ttl_limits[1][1],
            csrf_token_ttl_seconds=ttl_limits[2][1],
            require_email_verification=require_email_verification,
            email_verification_ttl_seconds=ttl_limits[3][1],
            password_reset_ttl_seconds=ttl_limits[4][1],
            auth_cookie_access_name=cookie_names[0],
            auth_cookie_refresh_name=cookie_names[1],
            auth_cookie_csrf_name=cookie_names[2],
            auth_cookie_secure=cookie_secure,
            auth_cookie_samesite=cookie_samesite,
            auth_cookie_domain=cookie_domain,
            auth_return_bearer_tokens=_bool("AUTH_RETURN_BEARER_TOKENS", False),
            auth_frontend_base_url=frontend_base_url,
            auth_login_limit=_int("AUTH_LOGIN_LIMIT", 8, minimum=1),
            auth_login_window_seconds=_int("AUTH_LOGIN_WINDOW_SECONDS", 60, minimum=1),
            auth_registration_limit=_int("AUTH_REGISTRATION_LIMIT", 5, minimum=1),
            auth_registration_window_seconds=_int(
                "AUTH_REGISTRATION_WINDOW_SECONDS", 3600, minimum=1
            ),
            auth_recovery_limit=_int("AUTH_RECOVERY_LIMIT", 5, minimum=1),
            auth_recovery_window_seconds=_int("AUTH_RECOVERY_WINDOW_SECONDS", 3600, minimum=1),
            auth_rate_limit_store_size=_int("AUTH_RATE_LIMIT_STORE_SIZE", 10_000, minimum=128),
            auth_state_prune_interval_seconds=_int(
                "AUTH_STATE_PRUNE_INTERVAL_SECONDS", 300, minimum=60
            ),
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            smtp_username=smtp_username,
            smtp_password=SecretValue(smtp_password),
            smtp_from_email=smtp_from_email,
            smtp_from_name=smtp_from_name,
            smtp_starttls=smtp_starttls,
            smtp_use_ssl=smtp_use_ssl,
            smtp_timeout_seconds=_float("SMTP_TIMEOUT_SECONDS", 10.0, minimum=1.0),
            email_outbox_encryption_key=SecretValue(outbox_key),
            email_outbox_poll_interval_seconds=_float(
                "EMAIL_OUTBOX_POLL_INTERVAL_SECONDS", 5.0, minimum=1.0
            ),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once; callers receive the same frozen instance."""
    return Settings.from_environment()


__all__: Final = ["Settings", "SecretValue", "get_settings"]
