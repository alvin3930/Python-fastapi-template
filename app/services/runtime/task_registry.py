from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from utils.logger import custom_print

TaskCallable = Callable[[], Awaitable[Any]]


class AsyncTaskRegistry:
    """Owns code-registered periodic jobs on the FastAPI/Uvicorn event loop."""

    __slots__ = ("_tasks", "_closed")

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._closed = False

    def add_periodic(
        self,
        name: str,
        callback: TaskCallable,
        *,
        interval_seconds: float,
        run_immediately: bool = False,
    ) -> None:
        if self._closed:
            raise RuntimeError("task registry is closed")
        if name in self._tasks:
            raise ValueError(f"periodic task {name!r} already exists")
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        self._tasks[name] = asyncio.create_task(
            self._run_periodic(name, callback, interval_seconds, run_immediately),
            name=f"maintenance:{name}",
        )

    async def _run_periodic(
        self, name: str, callback: TaskCallable, interval: float, immediate: bool
    ) -> None:
        if not immediate:
            await asyncio.sleep(interval)
        while True:
            try:
                await callback()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                custom_print(f"maintenance task failed: {exc!r}", level="ERROR", tag=name)
            await asyncio.sleep(interval)

    async def close(self, *, timeout_seconds: float = 5.0) -> None:
        self._closed = True
        tasks = tuple(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout_seconds
                )
            except TimeoutError:
                custom_print("maintenance task cancellation timed out", level="ERROR", tag="TASKS")
