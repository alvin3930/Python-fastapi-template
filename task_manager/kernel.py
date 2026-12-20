"""Main-thread supervisor that owns the single Uvicorn server thread."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import sysconfig
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from types import FrameType
from typing import Any

import uvicorn

from app.config import Settings, get_settings
from app.services.runtime.memory_store import memory_store
from utils.logger import STYLE, configure_logging, custom_print, log_event, shutdown_logging


class KernelSupervisor:
    """One-process kernel. No public runtime command socket/API is exposed."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._stop_requested = threading.Event()
        self._ready = threading.Event()
        self._server_stopped = threading.Event()
        self._server_thread: threading.Thread | None = None
        self._server: uvicorn.Server | None = None
        self._server_loop: asyncio.AbstractEventLoop | None = None
        self._server_error: BaseException | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._signal_handlers: dict[int, Any] = {}

    @staticmethod
    def _verify_free_threading(required: bool) -> None:
        gil_disabled_build = sysconfig.get_config_var("Py_GIL_DISABLED") == 1
        gil_enabled_fn = getattr(sys, "_is_gil_enabled", None)
        gil_enabled = True if gil_enabled_fn is None else bool(gil_enabled_fn())
        if required and (not gil_disabled_build or gil_enabled):
            raise RuntimeError(
                "A free-threaded CPython build with the GIL disabled is required. "
                f"Py_GIL_DISABLED={sysconfig.get_config_var('Py_GIL_DISABLED')!r}, "
                f"sys._is_gil_enabled()={gil_enabled!r}. Use CPython 3.14t and set PYTHON_GIL=0 "
                "before Python starts."
            )
        custom_print(
            f"free-threaded build={gil_disabled_build}; GIL enabled={gil_enabled}",
            level="INFO" if gil_disabled_build and not gil_enabled else "WARNING",
            tag="RUNTIME",
        )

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
            custom_print(f"Uvicorn host thread failed: {exc!r}", level="CRITICAL", tag="KERNEL")
        finally:
            self._server_stopped.set()

    def _start_server(self) -> None:
        # Import the fully constructed ASGI app before the runtime GIL check.
        from app.app import app

        self._verify_free_threading(self.settings.require_free_threading)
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
            count = memory_store.checkpoint(self.settings.shutdown_snapshot_path, lock_timeout=0.25)
            custom_print(f"emergency checkpoint saved {count} serializable entries", tag="KERNEL")
        except Exception as exc:
            custom_print(f"emergency checkpoint failed: {exc!r}", level="CRITICAL", tag="KERNEL")

    def run(self) -> int:
        self.settings.log_dir.mkdir(parents=True, exist_ok=True)
        self.settings.log_events_dir.mkdir(parents=True, exist_ok=True)
        self.settings.shutdown_snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        configure_logging(self.settings)
        self._install_signal_handlers()
        log_event("kernel.starting", tag="KERNEL", attributes={"pid": os.getpid()})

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
                custom_print(
                    f"server failed to become ready: {self._server_error!r}",
                    style=STYLE.default_error,
                    tag="KERNEL",
                )
                self._request_server_shutdown()
                if self._server_thread is not None:
                    self._server_thread.join(timeout=self.settings.shutdown_timeout_seconds)
                return 1

            custom_print(
                f"listening on http://{self.settings.host}:{self.settings.port}",
                style=STYLE.default_success,
                tag="KERNEL",
            )
            log_event(
                "kernel.ready",
                tag="KERNEL",
                attributes={"host": self.settings.host, "port": self.settings.port},
            )

            while not self._stop_requested.wait(timeout=0.5):
                if self._server_stopped.is_set():
                    break

            log_event("kernel.shutdown.requested", tag="KERNEL")
            shutdown_deadline = time.monotonic() + self.settings.shutdown_timeout_seconds
            self._request_server_shutdown()
            thread = self._server_thread
            if thread is not None:
                thread.join(timeout=max(0.0, shutdown_deadline - time.monotonic()))

            if thread is not None and thread.is_alive():
                custom_print(
                    "graceful shutdown deadline exceeded; attempting checkpoint",
                    level="CRITICAL",
                    tag="KERNEL",
                )
                self._emergency_checkpoint()
                if self.settings.shutdown_force_exit_on_timeout:
                    # Intentional last resort: Python cannot safely kill a stuck thread.
                    # Flush the independent event sink, then terminate the whole process.
                    shutdown_logging(timeout_seconds=0.25)
                    os._exit(2)
                return 2

            self._emergency_checkpoint()
            log_event("kernel.shutdown.complete", tag="KERNEL")
            return 0 if self._server_error is None else 1
        finally:
            self._restore_signal_handlers()
            shutdown_logging(timeout_seconds=1.5)


def main() -> int:
    return KernelSupervisor().run()


if __name__ == "__main__":
    raise SystemExit(main())
