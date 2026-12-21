"""Main-thread supervisor that owns the single Uvicorn server thread."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import sysconfig
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import FrameType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.config import Settings


class KernelSupervisor:
    """One-process kernel. No public runtime command socket/API is exposed."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self._memory_store: Any | None = None
        self._style: Any | None = None
        self._custom_print: Any | None = None
        self._log_event: Any | None = None
        self._configure_logging: Any | None = None
        self._shutdown_logging: Any | None = None
        self._stop_requested = threading.Event()
        self._ready = threading.Event()
        self._server_stopped = threading.Event()
        self._server_thread: threading.Thread | None = None
        self._server: Any | None = None
        self._server_loop: asyncio.AbstractEventLoop | None = None
        self._server_error: BaseException | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._signal_handlers: dict[int, Any] = {}

    @staticmethod
    def _bootstrap_env(name: str, default: str) -> str:
        """Read one bootstrap flag without importing dotenv or application modules."""
        if name in os.environ:
            return os.environ[name].strip()
        try:
            with open(".env", encoding="utf-8") as handle:
                for line in handle:
                    item = line.strip()
                    if not item or item.startswith("#"):
                        continue
                    if item.startswith("export "):
                        item = item[7:].lstrip()
                    key, separator, value = item.partition("=")
                    if separator and key.strip() == name:
                        return value.strip().strip("\"'")
        except OSError:
            pass
        return default

    @staticmethod
    def _verify_free_threading(required: bool) -> None:
        """Check the GIL before importing any application or extension module."""
        gil_disabled_build = sysconfig.get_config_var("Py_GIL_DISABLED") == 1
        gil_enabled_fn = getattr(sys, "_is_gil_enabled", None)

        def _gil_enabled() -> bool:
            return True if gil_enabled_fn is None else bool(gil_enabled_fn())

        gil_enabled = _gil_enabled()
        if required and (not gil_disabled_build or gil_enabled):
            raise RuntimeError(
                "A free-threaded CPython build with the GIL disabled is required. "
                f"Py_GIL_DISABLED={sysconfig.get_config_var('Py_GIL_DISABLED')!r}, "
                f"sys._is_gil_enabled()={gil_enabled!r}. Use CPython 3.14t and set PYTHON_GIL=0 "
                "before Python starts."
            )
        if not required:
            return

        # These imports are deliberately performed here, before app.config, FastAPI's
        # application graph, or the logging package is imported by the supervisor.
        # Check after each module because a native extension may silently re-enable GIL.
        modules = [
            "dotenv",
            "email_validator",
            "fastapi",
            "uvicorn",
            "sqlalchemy",
            "greenlet",
            "argon2",
            "jwt",
            "aiosqlite",
            "cryptography",
            "anyio",
        ]
        import importlib

        for module_name in modules:
            importlib.import_module(module_name)
            if _gil_enabled():
                raise RuntimeError(
                    f"Importing {module_name!r} enabled the GIL. Install a free-threaded-compatible "
                    "wheel/build for this dependency before deployment."
                )

        # Configuration is safe to import now: its optional native dependencies have
        # already been checked. Check asyncpg only when it is the configured DB driver.
        from app.config import get_settings

        settings = get_settings()
        database_url = settings.database_url.reveal()
        optional_modules = ["pyarrow"]
        if database_url.startswith(("postgresql+asyncpg:", "postgres+asyncpg:")):
            optional_modules.append("asyncpg")
        if settings.storage.enabled:
            provider_modules = {
                "aws_s3": ("boto3",),
                "supabase": ("boto3",),
                "azure_blob": ("azure.storage.blob",),
                "azure_files": ("azure.storage.fileshare",),
                "gcp": ("google.cloud.storage",),
            }
            for target in settings.storage.targets:
                optional_modules.extend(provider_modules.get(target.provider, ()))
                if target.provider in {"azure_blob", "azure_files"} and target.config.use_default_credential:
                    optional_modules.append("azure.identity")
        optional_modules = list(dict.fromkeys(optional_modules))
        for module_name in optional_modules:
            try:
                importlib.import_module(module_name)
            except ImportError as err:
                if module_name == "asyncpg":
                    raise RuntimeError(
                        "The configured PostgreSQL async driver 'asyncpg' is not installed"
                    ) from err
                if module_name != "pyarrow":
                    raise RuntimeError(
                        f"Configured storage provider requires optional dependency module {module_name!r}"
                    ) from err
                continue
            if _gil_enabled():
                raise RuntimeError(f"Importing optional module {module_name!r} enabled the GIL")

        # Argon2 can load its C backend lazily, so exercise the operation as well.
        from argon2 import PasswordHasher

        hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
        probe = hasher.hash("fastapi-kernel-startup-self-test")
        if not hasher.verify(probe, "fastapi-kernel-startup-self-test") or _gil_enabled():
            raise RuntimeError("Argon2 startup self-test failed or re-enabled the GIL")

    def _load_runtime(self) -> None:
        """Import application services only after the free-threading preflight."""
        if self.settings is None:
            required = self._bootstrap_env("REQUIRE_FREE_THREADING", "true").lower()
            if required not in {"1", "true", "yes", "on", "0", "false", "no", "off"}:
                raise ValueError("REQUIRE_FREE_THREADING must be a boolean value")
            self._verify_free_threading(required in {"1", "true", "yes", "on"})
            from app.config import get_settings

            self.settings = get_settings()
        else:
            self._verify_free_threading(self.settings.require_free_threading)

        from app.services.runtime.memory_store import memory_store
        from utils.logger import STYLE, configure_logging, custom_print, log_event, shutdown_logging

        self._memory_store = memory_store
        self._style = STYLE
        self._configure_logging = configure_logging
        self._custom_print = custom_print
        self._log_event = log_event
        self._shutdown_logging = shutdown_logging

    def _install_signal_handlers(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
            if signum is None:
                continue
            try:
                self._signal_handlers[int(signum)] = signal.getsignal(signum)
                signal.signal(signum, self._handle_signal)
            except (OSError, ValueError):
                continue

    def _restore_signal_handlers(self) -> None:
        for signum, handler in self._signal_handlers.items():
            try:
                signal.signal(signum, handler)
            except (OSError, ValueError):
                pass
        self._signal_handlers.clear()

    def _handle_signal(self, signum: int, frame: FrameType | None) -> None:
        # The signal handler only flips a thread-safe flag; no I/O or async work here.
        self._stop_requested.set()

    async def _serve(self) -> None:
        assert self._server is not None
        self._server_loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(
            max_workers=self.settings.thread_pool_max_workers,
            thread_name_prefix="app-worker",
        )
        self._server_loop.set_default_executor(self._executor)
        serve_task = asyncio.create_task(self._server.serve(), name="uvicorn-server")
        try:
            while not serve_task.done():
                if self._server.started:
                    self._ready.set()
                await asyncio.sleep(0.025)
            await serve_task
            if self._server.started:
                self._ready.set()
        finally:
            if not self._ready.is_set() and self._server_error is None:
                self._ready.set()

    def _server_thread_main(self) -> None:
        try:
            asyncio.run(self._serve())
        except BaseException as exc:
            self._server_error = exc
            self._ready.set()
            self._custom_print(
                f"Uvicorn host thread failed: {exc!r}", level="CRITICAL", tag="KERNEL"
            )
        finally:
            self._server_stopped.set()

    def _start_server(self) -> None:
        # The runtime preflight has already checked dependencies before app imports.
        import uvicorn

        from app.app import app

        # Keep Uvicorn's own graceful wait inside the supervisor's single
        # end-to-end shutdown budget. Lifespan teardown also consumes this budget.
        graceful_timeout = max(1, min(3, int(self.settings.shutdown_timeout_seconds / 3)))
        config = uvicorn.Config(
            app=app,
            host=self.settings.host,
            port=self.settings.port,
            log_level=self.settings.log_level.lower(),
            log_config=None,
            access_log=False,
            use_colors=False,
            reload=False,
            workers=1,
            lifespan="on",
            timeout_graceful_shutdown=graceful_timeout,
            timeout_keep_alive=self.settings.keep_alive_timeout,
            limit_concurrency=self.settings.max_concurrent_connections,
            backlog=self.settings.backlog,
            proxy_headers=self.settings.proxy_headers,
            forwarded_allow_ips=self.settings.forwarded_allow_ips,
            server_header=self.settings.server_header,
            date_header=self.settings.date_header,
        )
        self._server = uvicorn.Server(config)
        self._server_thread = threading.Thread(
            target=self._server_thread_main,
            name="uvicorn-host",
            daemon=True,
        )
        self._server_thread.start()

    def _request_server_shutdown(self) -> None:
        loop = self._server_loop
        server = self._server
        if loop is not None and loop.is_running() and server is not None:
            try:
                loop.call_soon_threadsafe(setattr, server, "should_exit", True)
            except RuntimeError:
                pass

    def _emergency_checkpoint(self) -> None:
        if not self.settings.shutdown_snapshot_enabled:
            return
        try:
            count = self._memory_store.checkpoint(
                self.settings.shutdown_snapshot_path, lock_timeout=0.25
            )
            self._custom_print(
                f"emergency checkpoint saved {count} serializable entries", tag="KERNEL"
            )
        except Exception as exc:
            self._custom_print(
                f"emergency checkpoint failed: {exc!r}", level="CRITICAL", tag="KERNEL"
            )

    def run(self) -> int:
        try:
            self._load_runtime()
        except Exception as exc:
            sys.stderr.write(
                f"[CRITICAL] [KERNEL] runtime preflight failed: {type(exc).__name__}: {exc}\n"
            )
            sys.stderr.flush()
            return 1
        assert self.settings is not None
        assert self._configure_logging is not None
        self.settings.log_dir.mkdir(parents=True, exist_ok=True)
        self.settings.log_events_dir.mkdir(parents=True, exist_ok=True)
        self.settings.shutdown_snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        self._configure_logging(self.settings)
        self._install_signal_handlers()
        self._log_event("kernel.starting", tag="KERNEL", attributes={"pid": os.getpid()})

        try:
            self._start_server()
            deadline = time.monotonic() + self.settings.startup_timeout_seconds
            while not self._ready.wait(timeout=0.1):
                if self._server_stopped.is_set():
                    break
                if time.monotonic() >= deadline:
                    self._server_error = TimeoutError("Uvicorn startup timed out")
                    break

            if (
                self._server_error is not None
                or not self._ready.is_set()
                or not self._server
                or not self._server.started
            ):
                self._custom_print(
                    f"server failed to become ready: {self._server_error!r}",
                    style=self._style.default_error,
                    tag="KERNEL",
                )
                self._request_server_shutdown()
                thread = self._server_thread
                if thread is not None:
                    thread.join(timeout=self.settings.shutdown_timeout_seconds)
                if thread is not None and thread.is_alive():
                    self._custom_print(
                        "startup did not stop within the shutdown deadline; attempting checkpoint",
                        level="CRITICAL",
                        tag="KERNEL",
                    )
                    self._emergency_checkpoint()
                    if self.settings.shutdown_force_exit_on_timeout:
                        self._shutdown_logging(timeout_seconds=0.25)
                        os._exit(2)
                    return 2
                return 1

            self._custom_print(
                f"listening on http://{self.settings.host}:{self.settings.port}",
                style=self._style.default_success,
                tag="KERNEL",
            )
            self._log_event(
                "kernel.ready",
                tag="KERNEL",
                attributes={"host": self.settings.host, "port": self.settings.port},
            )

            while not self._stop_requested.wait(timeout=0.5):
                if self._server_stopped.is_set():
                    break

            self._log_event("kernel.shutdown.requested", tag="KERNEL")
            shutdown_deadline = time.monotonic() + self.settings.shutdown_timeout_seconds
            self._request_server_shutdown()
            thread = self._server_thread
            if thread is not None:
                thread.join(timeout=max(0.0, shutdown_deadline - time.monotonic()))

            if thread is not None and thread.is_alive():
                self._custom_print(
                    "graceful shutdown deadline exceeded; attempting checkpoint",
                    level="CRITICAL",
                    tag="KERNEL",
                )
                self._emergency_checkpoint()
                if self.settings.shutdown_force_exit_on_timeout:
                    # Intentional last resort: Python cannot safely kill a stuck thread.
                    # Flush the independent event sink, then terminate the whole process.
                    self._shutdown_logging(timeout_seconds=0.25)
                    os._exit(2)
                return 2

            self._emergency_checkpoint()
            self._log_event("kernel.shutdown.complete", tag="KERNEL")
            return 0 if self._server_error is None else 1
        finally:
            self._restore_signal_handlers()
            self._shutdown_logging(timeout_seconds=1.5)


def main() -> int:
    return KernelSupervisor().run()


if __name__ == "__main__":
    raise SystemExit(main())
