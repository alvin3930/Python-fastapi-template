from __future__ import annotations

import json
import os
import queue
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class EventWriter:
    """Bounded producer queue + one append-only NDJSON writer thread."""

    def __init__(self, directory: Path, *, max_queue_size: int, flush_interval: float) -> None:
        self.directory = directory
        self.flush_interval = flush_interval
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=max_queue_size)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._written = 0

    def start(self) -> None:
        with self._lock:
            if self._thread is not None or self._closed:
                return
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                self.directory.chmod(0o700)
            except OSError:
                pass
            self._thread = threading.Thread(
                target=self._run, name="structured-event-writer", daemon=True
            )
            self._thread.start()

    def emit(self, event: dict[str, Any]) -> None:
        write_inline = False
        with self._lock:
            if self._closed:
                return
            if self._thread is None:
                self.start()
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                # Preserve events under saturation; slow callers only on the overload path.
                write_inline = True
        if write_inline:
            try:
                self._write_batch([event])
            except Exception as exc:
                self._report_failure(exc)

    def _target_for(self, event: dict[str, Any]) -> Path:
        timestamp = str(event.get("timestamp") or datetime.now(UTC).isoformat())
        day = timestamp[:10].replace("-", "")
        return self.directory / f"events-{day}.ndjson"

    def _write_batch(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        grouped: dict[Path, list[str]] = {}
        for event in events:
            path = self._target_for(event)
            grouped.setdefault(path, []).append(
                json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=str)
            )
        with self._lock:
            for path, lines in grouped.items():
                descriptor = os.open(
                    path,
                    os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                    0o600,
                )
                try:
                    os.chmod(path, 0o600)
                    with os.fdopen(
                        descriptor, "a", encoding="utf-8", buffering=64 * 1024
                    ) as handle:
                        descriptor = -1
                        handle.write("\n".join(lines) + "\n")
                        handle.flush()
                finally:
                    if descriptor >= 0:
                        os.close(descriptor)
                self._written += len(lines)

    @staticmethod
    def _report_failure(error: Exception) -> None:
        # The logging subsystem cannot report its own sink failure through itself.
        try:
            sys.stderr.write(f"[CRITICAL] [LOGGER] structured event write failed: {error!r}\n")
            sys.stderr.flush()
        except Exception:
            pass

    def _is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def _run(self) -> None:
        while True:
            try:
                first = self._queue.get(timeout=min(self.flush_interval, 0.25))
            except queue.Empty:
                if self._is_closed() and self._queue.empty():
                    return
                continue
            batch = [first]
            while True:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            try:
                self._write_batch(batch)
            except Exception as exc:
                self._report_failure(exc)
            finally:
                for _ in batch:
                    self._queue.task_done()
            if self._is_closed() and self._queue.empty():
                return

    def close(self, *, timeout_seconds: float = 2.0) -> None:
        with self._lock:
            if self._closed:
                thread = self._thread
            else:
                self._closed = True
                thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, timeout_seconds))

    @property
    def written_count(self) -> int:
        with self._lock:
            return self._written
