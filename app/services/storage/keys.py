"""Object-key validation and provider-prefix handling."""

from __future__ import annotations

from pathlib import PurePosixPath


def normalize_key(value: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError("Storage object keys must be strings")
    if value == "" and allow_empty:
        return ""
    if value.startswith("/") or "\\" in value or "\x00" in value:
        raise ValueError("Storage object keys must be non-empty relative POSIX paths")
    if allow_empty:
        value = value[:-1] if value.endswith("/") else value
        if value == "":
            return ""
    if not value:
        raise ValueError("Storage object keys must be non-empty relative POSIX paths")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Storage object keys cannot contain empty, '.' or '..' segments")
    return PurePosixPath(*parts).as_posix()


def join_key(
    prefix: str, key: str, *, allow_empty_key: bool = False
) -> str:
    clean_key = normalize_key(key, allow_empty=allow_empty_key)
    clean_prefix = normalize_key(prefix, allow_empty=True)
    return "/".join(part for part in (clean_prefix, clean_key) if part)


def strip_prefix(key: str, prefix: str) -> str | None:
    clean_key = normalize_key(key)
    clean_prefix = normalize_key(prefix, allow_empty=True)
    if not clean_prefix:
        return clean_key
    if clean_key == clean_prefix:
        return ""
    if not clean_key.startswith(f"{clean_prefix}/"):
        return None
    return clean_key[len(clean_prefix) + 1 :]
