# FastAPI Kernel Template (Python 3.14 free-threaded)

A deliberately single-process FastAPI scaffold with:

- CPython 3.14 free-threaded runtime verification (`3.14t`, GIL must remain disabled).
- Uvicorn hosted on a dedicated thread owned by a main-thread supervisor.
- Async SQLAlchemy sessions/engine plus a separate synchronous engine/session factory.
- Versioned API routing (`/api/v1/...`) and thin routers delegating to `app/services`.
- Immutable, environment-only settings loaded once at startup.
- A thread-safe, TTL-aware in-process memory store.
- A task registry for fixed, code-defined maintenance jobs.
- A styled `custom_print` / no-op-when-disabled `debug_print` logger.
- A bounded structured event queue writing normalized NDJSON, with optional Parquet export.
- A 10-second graceful-shutdown deadline and configurable emergency process exit.

## Important architecture decisions

### One process, one Uvicorn server, one event loop

The supervisor is the process's main thread. It starts the Uvicorn server in one child **thread**. FastAPI, the memory store, and application services therefore live in one process and share normal memory. This template intentionally does not enable Uvicorn workers, reload, or a second application process. The `THREAD_POOL_MAX_WORKERS` setting caps both the asyncio default executor and AnyIO's worker-thread limiter used by synchronous FastAPI endpoints/dependencies.

Async endpoints still run on one event loop: free-threading does not make CPU-bound synchronous code inside an `async def` execute in parallel. Offload CPU-heavy or blocking work to the bounded worker pool (for example, `await anyio.to_thread.run_sync(cpu_bound_function, value)`) and keep database sessions request/task scoped.

Do not increase Uvicorn's worker count to get parallelism while relying on this in-process memory store. Multiple workers are separate processes with separate Python heaps. If you later need multiple app processes or machines, move shared state to an explicit shared system (for example PostgreSQL) and treat the memory store as a per-process cache.

### A Python thread cannot be force-killed safely

Python has no safe API to terminate an arbitrary thread. Shutdown is cooperative: the supervisor asks Uvicorn to stop, waits up to `SHUTDOWN_TIMEOUT_SECONDS` (default 10), checkpoints JSON-serializable memory-store values, and flushes logs. If the server thread remains alive and `SHUTDOWN_FORCE_EXIT_ON_TIMEOUT=true`, the supervisor calls `os._exit(2)` to terminate the **whole process**. This is an emergency hard exit: it bypasses `finally` blocks, interpreter cleanup, and database rollback. The checkpoint is best-effort, not a guarantee that arbitrary in-flight state is recoverable. Leave this enabled only if the hard deadline is more important than cleanup guarantees.

The only external lifecycle control is the OS process signal (`SIGINT` / `SIGTERM`, plus `SIGBREAK` where available). There is deliberately no remotely callable shutdown endpoint or runtime command API.

### Event data: NDJSON first, Parquet in batches

Parquet is columnar and should be written in batches, not appended once per log message. The runtime therefore writes a normalized, append-friendly NDJSON event journal (`logs/events/*.ndjson`) through a bounded queue and one writer thread. When the queue is saturated, the caller falls back to a synchronized write rather than silently dropping an event. Use the optional exporter to compact journal files into Parquet for analytics. It processes the NDJSON journal in bounded batches (default 8,192 records) rather than loading an entire day into memory:

```bash
uv sync --extra analytics
uv run python -m utils.logger.parquet_exporter --source ./logs/events --destination ./logs/parquet
```

The event journal is independently controlled by `LOG_EVENTS_ENABLED`; `LOG_TO_FILE` controls the optional human-readable rotating log file.

## Install

Install a CPython 3.14 **free-threaded** build. The official free-threading guide explains how to identify it; `python -VV` should say `free-threading build` and `sysconfig.get_config_var("Py_GIL_DISABLED")` should be `1`.

With [uv](https://docs.astral.sh/uv/):

```bash
uv python install 3.14t
uv venv --python 3.14t
uv sync --extra postgres --extra dev
cp .env.example .env
```

The app itself reads environment variables only; it does not load `.env` files. Export the values in your shell, or use your deployment platform's environment injection. Example on Linux/macOS:

```bash
set -a
. ./.env
set +a
PYTHON_GIL=0 uv run --python 3.14t python run.py
```

PowerShell:

```powershell
Get-Content .env | Where-Object { $_ -match '^\\s*[^#][^=]*=' } | ForEach-Object {
  $name, $value = $_ -split '=', 2
  [Environment]::SetEnvironmentVariable($name.Trim(), $value.Trim(), 'Process')
}
$env:PYTHON_GIL = '0'
uv run --python 3.14t python run.py
```

`PYTHON_GIL=0` is set **before** Python starts. This prevents an unmarked native extension from silently turning the GIL back on. Keep `REQUIRE_FREE_THREADING=true`; startup will fail if the interpreter is not a free-threaded build or if the GIL is enabled after the application's imports.

For a regular (GIL-enabled) interpreter during local development only, set `REQUIRE_FREE_THREADING=false` and do not set `PYTHON_GIL=0`. That mode does not meet the requested runtime target.

## Run

```bash
uv run python run.py
```

Open:

- `GET http://127.0.0.1:8000/api/v1/health/live`
- `GET http://127.0.0.1:8000/api/v1/health/ready`
- `GET http://127.0.0.1:8000/api/v1/auth/users/count`
- `GET http://127.0.0.1:8000/docs`

The default database is SQLite for a minimal local boot. For PostgreSQL, install the optional drivers and set `DATABASE_URL` to `postgresql+asyncpg://...` and `SYNC_DATABASE_URL` to `postgresql+pg8000://...`.

## Database workflow

Models live in `app/database/entities`. `Base.metadata.create_all()` is not used at runtime. Create and apply Alembic migrations instead:

```bash
uv run alembic revision --autogenerate -m "initial schema"
uv run alembic upgrade head
```

The synchronous URL is used by Alembic. The runtime async engine is created once during FastAPI startup and disposed during shutdown. Never share an `AsyncSession` across concurrent tasks; each dependency invocation gets its own session.

## Logger usage

```python
from utils.logger import STYLE, custom_print, debug_print

custom_print(
    "hello ", "world",
    tag="test",
    style=STYLE.default_info,
    endl="*",
    redact_secrets=True,
    include_trace=True,
)

debug_print("expensive debug detail: %s", detail, tag="db")
```

- `sep`, `end`, `file`, and `flush` follow `print` semantics.
- `endl` is an additional suffix (the normal `end` still defaults to a newline).
- `%` formatting is supported when the first argument is a format string and additional positional arguments are supplied.
- Styles may be combined, e.g. `style=(STYLE.bold, STYLE.cyan)`.
- `debug_print` returns immediately before formatting or stack inspection when `DEBUG=false`.
- Secret-looking key/value pairs and bearer tokens are redacted by default. Explicitly setting `redact_secrets=False` disables that protection; avoid doing so for untrusted or credential-bearing values.

## Adding an API feature

1. Add request/response types in `app/api/v1/<feature>/schema.py`.
2. Add a thin `router.py` that calls `get_service_entrypoint`.
3. Put business logic in `app/services/<feature>/`.
4. Add the router to `app/api/v1/version_router.py`.
5. Add SQLAlchemy entities under `app/database/entities/` and generate an Alembic migration.

## Free-threading caveats

Python 3.14's no-GIL build is officially supported by CPython, but that does not make every third-party extension automatically safe. This template uses minimum versions chosen for their documented free-threading work (notably SQLAlchemy, greenlet, and asyncpg). `greenlet` still documents caveats on free-threaded builds; `asyncpg` describes its initial support as experimental. Re-run the supplied check and your own concurrency/integration tests whenever dependencies or native wheels change. Do not add `uvloop`, `httptools`, compression/image/numeric native extensions, or other C/Rust extensions without verifying the exact free-threaded wheel and runtime behavior.

Check the interpreter and currently loaded GIL state:

```bash
uv run python scripts/check_free_threading.py
```

## Project layout

```text
app/
  app.py                    # FastAPI object + app factory
  config.py                 # immutable environment settings
  lifespan.py               # app startup/shutdown
  middleware/request_audit.py
  database/
    base.py
    entities/
    engine_maker/           # async + sync engine factories
    session_maker/          # async + sync session factories
  api/
    router.py               # /api aggregator
    v1/
      version_router.py     # /v1 aggregator
      auth/ passkey/ oauth/ health/
  services/
    entrypoint.py           # compact dependency facade
    auth/
    runtime/
      memory_store.py
      task_registry.py
task_manager/
  kernel.py                 # main-thread supervisor / Uvicorn owner
utils/logger/
  logger.py                 # custom_print / debug_print / styling
  event_writer.py           # structured NDJSON sink
  parquet_exporter.py       # optional batch exporter
alembic/
tests/
```
