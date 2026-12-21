from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any


@dataclass(slots=True)
class _Entry:
    value: Any
    expires_at: float | None


class MemoryStore:
    """Process-local TTL store guarded by a real lock (no loop-bound asyncio primitives)."""

    __slots__ = ("_data", "_lock")

    def __init__(self) -> None:
        self._data: dict[str, _Entry] = {}
        self._lock = RLock()

    def set(self, key: str, value: Any, *, ttl_seconds: float | None = None) -> None:
        if not key:
            raise ValueError("key must be non-empty")
        if ttl_seconds is not None and not math.isfinite(ttl_seconds):
            raise ValueError("ttl_seconds must be finite")
        expiry = None if ttl_seconds is None else time.monotonic() + max(0.0, ttl_seconds)
        with self._lock:
            self._data[key] = _Entry(value=copy.deepcopy(value), expires_at=expiry)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return default
            if entry.expires_at is not None and entry.expires_at <= time.monotonic():
                self._data.pop(key, None)
                return default
            return copy.deepcopy(entry.value)

    def pop(self, key: str, default: Any = None) -> Any:
        with self._lock:
            entry = self._data.pop(key, None)
            if entry is None:
                return default
            if entry.expires_at is not None and entry.expires_at <= time.monotonic():
                return default
            return copy.deepcopy(entry.value)

    def prune_expired(self) -> int:
        now = time.monotonic()
        with self._lock:
            expired = [
                key
                for key, item in self._data.items()
                if item.expires_at is not None and item.expires_at <= now
            ]
            for key in expired:
                self._data.pop(key, None)
            return len(expired)

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def checkpoint(self, path: Path, *, lock_timeout: float = 0.5) -> int:
        """Persist only JSON-serializable, non-expired entries using atomic replace."""
        acquired = self._lock.acquire(timeout=lock_timeout)
        if not acquired:
            return 0
        try:
            now = time.monotonic()
            serializable: dict[str, Any] = {}
            for key, entry in self._data.items():
                if entry.expires_at is not None and entry.expires_at <= now:
                    continue
                try:
                    json.dumps(entry.value, separators=(",", ":"))
                except (TypeError, ValueError):
                    continue
                remaining = None if entry.expires_at is None else max(0.0, entry.expires_at - now)
                serializable[key] = {"value": entry.value, "remaining_ttl": remaining}
        finally:
            self._lock.release()

        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(serializable, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, path)
        except Exception:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise
        return len(serializable)

    def restore(self, path: Path) -> int:
        if not path.exists():
            return 0
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("memory snapshot exceeds the 16 MiB safety limit")
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
        if not isinstance(raw, dict) or len(raw) > 100_000:
            raise ValueError("memory snapshot has an invalid root or too many entries")
        now = time.monotonic()
        restored: dict[str, _Entry] = {}
        for key, item in raw.items():
            if not isinstance(key, str) or not key or not isinstance(item, dict):
                raise ValueError("memory snapshot contains an invalid entry")
            ttl = item.get("remaining_ttl")
            if ttl is not None:
                ttl = float(ttl)
                if not math.isfinite(ttl) or ttl < 0:
                    raise ValueError("memory snapshot contains an invalid TTL")
            restored[key] = _Entry(
                value=item.get("value"),
                expires_at=None if ttl is None else now + ttl,
            )
        with self._lock:
            self._data.update(restored)
        return len(restored)


memory_store = MemoryStore()
