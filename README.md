# FastAPI Kernel

A modular, security-first FastAPI application foundation designed for CPython 3.14 free-threaded deployments, PostgreSQL, async SQLAlchemy, and a single-process runtime supervisor.

The project is intentionally opinionated: API handlers stay thin, domain work is performed in services, persistence is explicit, secrets are treated as secrets, and expensive password operations are bounded and moved off the event loop.

> **Runtime target:** CPython 3.14 free-threaded (`3.14t`) with the GIL disabled. A normal CPython 3.14 interpreter is not equivalent. The startup supervisor refuses to serve when `REQUIRE_FREE_THREADING=true` and the process is not actually running without the GIL.

## 1. What is included

- FastAPI application factory, versioned routers, lifespan management, security headers, request-size limits, trusted-host validation, CORS, request IDs, and structured request audit events.
- Async SQLAlchemy 2.1 session and engine factories, separate synchronous engine support for Alembic, UUID entities, explicit migrations, and PostgreSQL-first production configuration. The `asyncio` install extra is explicitly enabled because SQLAlchemy 2.1 no longer installs `greenlet` by default.
- Email/password registration and login, Argon2id password hashing, email verification, password recovery, password change, short-lived JWT access tokens, rotating opaque refresh tokens, token-family reuse detection, revocable sessions, CSRF protection, and in-process rate limiting.
- SMTP email delivery using the Python standard library. Development mode can return one-time action links in API responses when SMTP is not configured. Those links are never returned in production.
- A bounded, thread-safe in-process MemoryStore, periodic maintenance tasks, structured NDJSON event journaling, and optional Parquet export.
- Main-thread supervisor with one Uvicorn server thread, controlled worker-pool sizing, graceful shutdown, best-effort snapshots, and a hard shutdown deadline.
- Unit, database metadata, auth-service, token, CSRF, and runtime utility tests.

OAuth and WebAuthn/passkey modules are **extension points only**. They intentionally do not pretend to implement either protocol. The current complete authentication path is email and password.

## 2. Architecture

```text
KernelSupervisor (main thread / one process)
  ├── Uvicorn server thread
  │     └── ASGI event loop
  │           ├── HTTP middleware
  │           ├── /api/v1 routers
  │           ├── request-scoped service layer
  │           ├── AsyncSession → PostgreSQL
  │           └── periodic task registry
  ├── thread-safe MemoryStore
  ├── bounded logging/event writer
  └── graceful shutdown + snapshot coordinator
```

### Module map

```text
app/
  app.py                    # FastAPI factory and middleware composition
  config.py                 # Frozen, validated environment settings
  lifespan.py               # Startup, maintenance, shutdown
  api/
    router.py               # API root
    v1/
      version_router.py     # Version router aggregation
      auth/                 # Schemas and HTTP-only orchestration
      health/               # Liveness and database readiness
      oauth/                # Provider discovery extension point
      passkey/              # WebAuthn extension point
  database/
    base.py                 # Declarative base and common mixins
    dependencies.py         # Request-scoped AsyncSession dependency
    engine_maker/           # Async and sync engine factories
    entities/               # User, password, identity, session, token models
    session_maker/          # Async and sync session factories
  security/
    passwords.py            # Bounded Argon2id operations
    tokens.py               # JWT and opaque token primitives
    csrf.py                 # Signed double-submit CSRF tokens
    cookies.py              # Central cookie policy
    dependencies.py         # Session-backed current-user dependency
task_manager/               # Main process supervisor
utils/logger/               # Human logs, NDJSON event writer, Parquet export
alembic/                    # Schema migration environment and revisions
tests/                      # Automated tests
scripts/                    # Runtime verification and launch helpers
```

### Design constraints

- Use **one Uvicorn worker**. The MemoryStore and in-process rate limiter are intentionally process-local. Multiple workers would create independent stores and independent rate-limit buckets.
- Never share an `AsyncSession` between concurrent tasks. A request receives its own session through dependency injection.
- API routers validate inputs, apply request policies, call services, and shape responses. Password hashing, token rotation, verification, and reset logic live in services/security modules.
- The application does not auto-create database tables. Schema changes are versioned through Alembic.
- The supervisor can request cooperative thread shutdown; Python cannot safely force-kill an arbitrary stuck thread. A process-level emergency exit is the configured last resort after the shutdown deadline.

## 3. Supported authentication flow

### Register

`POST /api/v1/auth/register`

Request:

```json
{
  "email": "person@example.com",
  "password": "a long unique passphrase",
  "display_name": "Person"
}
```

- Email is validated and stored in normalized/case-folded form.
- Passwords must be at least 12 characters, at most 128 characters, and no more than 1024 UTF-8 bytes.
- Passwords are hashed with Argon2id. Plaintext passwords are never stored.
- A single-use email-verification token is generated and only its SHA-256 digest is stored. When SMTP is configured, the message is placed into the encrypted database outbox in the same transaction.
- The public response is deliberately generic to reduce account enumeration.
- In development/test mode with no SMTP host, the response can include `development_verification_url`. Production configuration never returns it.

### Verify email

`POST /api/v1/auth/verify-email`

```json
{"token": "one-time-token-from-email-link"}
```

The frontend verification page reads the token from the URL fragment, posts it to this endpoint, and immediately removes the fragment from browser history. Email links use `#token=...` fragments rather than query parameters so the token is not sent in HTTP Referer headers.

### Login

`POST /api/v1/auth/login`

```json
{
  "email": "person@example.com",
  "password": "a long unique passphrase"
}
```

On success, the API sets:

- `access_token`: short-lived, signed JWT; HttpOnly.
- `refresh_token`: opaque random token; HttpOnly; scoped to `/api/v1/auth`.
- `csrf_token`: signed CSRF token; readable by the frontend and required in `X-CSRF-Token` for cookie-authenticated state changes.

The default response does not expose the access token in JSON. Set `AUTH_RETURN_BEARER_TOKENS=true` only when a non-browser client explicitly needs it; the response will then include a bearer token as well as setting cookies.

### Refresh, logout, profile

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/auth/refresh` | Rotate refresh token and issue a new access token. Requires CSRF header. |
| `POST` | `/api/v1/auth/logout` | Revoke the current device's refresh-token family. Requires CSRF header. |
| `GET` | `/api/v1/auth/me` | Return the authenticated user's profile. |
| `GET` | `/api/v1/auth/sessions` | List active sessions for the current account; identifies the current session without exposing IP hashes or refresh tokens. |
| `POST` | `/api/v1/auth/sessions/{session_id}/revoke` | Revoke one device/login session family. Requires CSRF header. |
| `POST` | `/api/v1/auth/sessions/revoke-all` | Revoke all active sessions and sign out the current browser. Requires CSRF header. |

Each refresh token is random and stored only as a digest. Rotation revokes the old session row and creates a replacement in the same token family. Reuse of a previously rotated token revokes all still-active sessions in that family. Session-management operations revoke a complete device/login family, not merely one rotated token row. Access tokens are checked against the session table on each authenticated request, enabling immediate revocation and password-change invalidation.

### Password recovery and change

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/auth/resend-verification` | Resend email verification instructions. |
| `POST` | `/api/v1/auth/password-reset/request` | Request a password reset; response is non-enumerating. |
| `POST` | `/api/v1/auth/password-reset/confirm` | Consume a single-use reset token and set a new password. |
| `POST` | `/api/v1/auth/password/change` | Change password for the authenticated account. Requires CSRF header. |

A successful password reset/change increments `users.auth_version` and revokes all active sessions. Users must sign in again.

## 4. Authentication data model

| Table | Purpose |
|---|---|
| `users` | Account identity, normalized email, activation and verification state, auth version. |
| `password_credentials` | One local password hash per user, password-change timestamp. |
| `auth_identities` | Provider identities for future OAuth/passkey integrations. |
| `auth_sessions` | Refresh-token hash, family, expiry, revocation, replacement link, coarse client metadata. |
| `auth_tokens` | Hashed, expiring, single-use email-verification and password-reset tokens. |
| `email_outbox` | Durable, leased, retryable email jobs; message body and action link encrypted at rest. |

Sensitive credential/token material is stored as hashes; raw refresh/action tokens are returned only to the client through cookies or the email delivery path. User deletion cascades to credentials, sessions, identities, and tokens.

## 5. Security controls

- **Passwords:** Argon2id (`time_cost=3`, `memory_cost=64 MiB`, `parallelism=2`). Password operations run in worker threads and a process-wide semaphore caps concurrent Argon2 work to two operations.
- **JWT:** HS256 only; fixed algorithm allow-list; issuer, audience, expiry, not-before, issue time, subject, session ID, token ID, and auth-version claims are validated.
- **Refresh tokens:** 384-bit opaque random secrets; SHA-256 digest at rest; single-use rotation; token-family reuse response.
- **CSRF:** signed nonce/timestamp token with HMAC-SHA256, cookie/header double submit, constant-time comparison, and expiry.
- **Email tokens:** cryptographically random, hashed at rest, purpose-scoped, expiring, and atomically claimed before completion. Email bodies/action links are Fernet-encrypted in the durable outbox; encrypted payloads are erased after delivery or terminal failure.
- **Enumeration resistance:** generic registration, resend, and reset responses; dummy Argon2 verification for unknown login/registration addresses.
- **Rate limiting:** bounded, thread-safe sliding windows by client address and address+identifier. This is intentionally local to the one-process runtime. Put equivalent or stricter limits at the reverse proxy/WAF if the service is ever replicated.
- **Browser controls:** explicit CORS origins, TrustedHost validation, request body limit, CSP, frame denial, MIME sniffing protection, referrer policy, permissions policy, and no-store headers on auth responses.
- **Secrets:** secret values are redacted from settings repr; staging/production refuse weak/equal JWT and CSRF keys, development database URLs, insecure cookies, wildcard hosts, untrusted forwarded-IP configuration, non-HTTPS browser origins, debug mode, and enabled docs.
- **Local state and logs:** snapshots, NDJSON journals, and rotating application logs use owner-only file permissions where supported; snapshots reject non-finite TTLs and oversized/corrupt input.
- **Audit:** request events exclude query strings and bodies; authentication events never log passwords, cookies, JWTs, or action tokens.

No single application-level control replaces TLS, a hardened reverse proxy, secure secret storage, database backups, patching, monitoring, or an incident-response process.

## 6. Installation and local development

Use the free-threaded CPython build that matches `.python-version`:

```bash
uv python install 3.14t
uv venv --python 3.14t
uv sync --extra postgres --extra dev
cp .env.example .env
```

Set `REQUIRE_FREE_THREADING=true` and `PYTHON_GIL=0` before Python starts. On shells that do not automatically read `.env`, load it into the environment first, or use the provided launch scripts.

SQLite is configured for local development. For PostgreSQL, install the `postgres` extra and set both URLs:

```dotenv
DATABASE_URL=postgresql+asyncpg://app_user:strong-password@127.0.0.1:5432/app_db
SYNC_DATABASE_URL=postgresql+pg8000://app_user:strong-password@127.0.0.1:5432/app_db
```

Run schema migrations before starting the application:

```bash
uv run alembic upgrade head
uv run python run.py
```

Check free-threaded imports before deployment:

```bash
PYTHON_GIL=0 uv run python scripts/check_free_threading.py
```

The checker imports required runtime dependencies one by one and detects if an extension import re-enables the GIL. If a package has no free-threaded-compatible wheel/build, do not silently claim that the service is running without the GIL.

### SMTP configuration and delivery outbox

Set `SMTP_HOST`, `SMTP_PORT`, and `SMTP_FROM_EMAIL`. Request handlers never wait for SMTP: the account/token and encrypted email-outbox row are committed atomically, then a bounded maintenance worker sends messages outside the request path. Failed delivery is retried with exponential backoff up to five attempts. Each job is leased while being sent, and expired leases are recoverable after a process crash. Delivery is at-least-once: a crash after the SMTP server accepts a message but before the database marks it sent can cause a duplicate email. The action token itself remains single-use.

`EMAIL_OUTBOX_ENCRYPTION_KEY` must be a valid Fernet key. Generate one with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Use a dedicated secret-store value in production; never reuse the JWT or CSRF key. The outbox payload contains bearer action links, so this key is security-critical. Drain pending outbox jobs before rotating it; this version uses one active key and does not transparently decrypt records encrypted with an older key. Sent/terminal rows have their encrypted payload erased and metadata is pruned after 30 days.

For authenticated SMTP, configure both `SMTP_USERNAME` and `SMTP_PASSWORD`. Use either `SMTP_STARTTLS=true` (typically port 587) or `SMTP_USE_SSL=true` (typically port 465), never both. Certificate verification is enabled by the standard-library TLS defaults.

For staging/production, `SMTP_HOST` and `EMAIL_OUTBOX_ENCRYPTION_KEY` are mandatory because verification and password recovery depend on email delivery. Production and staging also require PostgreSQL (`asyncpg` for the ASGI application and `pg8000` for Alembic), HTTPS frontend/CORS origins, explicit hosts/proxy IPs, and independent 64+ byte JWT and CSRF secrets. Use a deployment `AUTH_FRONTEND_BASE_URL` with HTTPS. Email templates are intentionally plain text and contain no external tracking pixels.

## 7. Production configuration checklist

At minimum:

```dotenv
APP_ENV=production
DEBUG=false
DOCS_ENABLED=false
REQUIRE_FREE_THREADING=true
PYTHON_GIL=0
JWT_SECRET_KEY=<independent 64+ byte random secret>
CSRF_SECRET_KEY=<different independent 64+ byte random secret>
AUTH_COOKIE_SECURE=true
AUTH_COOKIE_SAMESITE=strict
CORS_ALLOWED_ORIGINS=https://app.example.com
ALLOWED_HOSTS=api.example.com
FORWARDED_ALLOW_IPS=10.0.0.10/32
DATABASE_URL=postgresql+asyncpg://...
SYNC_DATABASE_URL=postgresql+pg8000://...
SMTP_HOST=smtp.example.com
SMTP_STARTTLS=true
EMAIL_OUTBOX_ENCRYPTION_KEY=<Fernet key from Fernet.generate_key()>
AUTH_FRONTEND_BASE_URL=https://app.example.com
```

Use a managed secret store or orchestrator secret injection for real credentials. Do not commit `.env`, production JWT keys, SMTP passwords, or database passwords.

Deploy behind TLS termination and configure `FORWARDED_ALLOW_IPS` with only the actual trusted proxy addresses. Do not use `*` for forwarded IPs in production. The proxy should enforce connection/request limits and distributed rate limits before requests reach this process.

## 8. Tests and schema verification

GitHub Actions runs the same core checks on CPython 3.14 free-threaded: dependency/GIL preflight, Ruff, pytest, Alembic upgrade, and migration drift validation. The workflow intentionally fails if a required native extension re-enables the GIL.


```bash
uv run pytest
uv run alembic check
```

The async auth-service integration tests use `aiosqlite` (a required runtime dependency). They cover registration, verification, case-insensitive email normalization, login, refresh rotation, session-family revocation, password reset, password update, and encrypted outbox payload handling. Run the suite and migration checks on the exact Python 3.14t deployment image before release.

## 9. Free-threading status and limitations

CPython 3.14's free-threaded build is an officially supported optional interpreter build, but importing a C extension that does not declare free-threading support can automatically enable the GIL. The startup checker verifies the interpreter before and after importing the required package set. The project's locks, bounded queues, session-per-request discipline, and single-process ownership are designed to avoid reliance on implicit GIL serialization.

This repository does **not** claim that every third-party dependency is certified for no-GIL operation on every platform. Validate the exact wheel set, platform, and deployment image with `scripts/check_free_threading.py` and a workload test. See the Python documentation for [free-threading support](https://docs.python.org/3.14/howto/free-threading-python.html) and [extension-module requirements](https://docs.python.org/3.14/howto/free-threading-extensions.html).

The current implementation is a strong application foundation, not an audited identity provider. Before public launch, complete frontend integration, configure SMTP and production secrets, run dependency and container scans, perform load/concurrency tests on the target `3.14t` build, and commission an independent security review.
