"""Bounded Argon2id password hashing, offloaded from the ASGI event loop."""

from __future__ import annotations

from functools import lru_cache
from threading import BoundedSemaphore

import anyio
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# Each operation consumes 64 MiB. Two simultaneous operations cap the password
# subsystem near 128 MiB, instead of allowing request bursts to exhaust the host.
_HASH_CAPACITY = BoundedSemaphore(value=2)


@lru_cache(maxsize=1)
def _hasher() -> PasswordHasher:
    return PasswordHasher(time_cost=3, memory_cost=65_536, parallelism=2, hash_len=32, salt_len=16)


def validate_password_policy(password: str) -> None:
    if len(password) < 12:
        raise ValueError("Password must contain at least 12 characters")
    if len(password) > 128 or len(password.encode("utf-8")) > 1024:
        raise ValueError("Password must not exceed 128 characters or 1024 UTF-8 bytes")


def _hash_sync(password: str) -> str:
    with _HASH_CAPACITY:
        return _hasher().hash(password)


def _verify_sync(password: str, password_hash: str) -> bool:
    with _HASH_CAPACITY:
        try:
            return _hasher().verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False


def _needs_rehash_sync(password_hash: str) -> bool:
    with _HASH_CAPACITY:
        return _hasher().check_needs_rehash(password_hash)


async def hash_password(password: str) -> str:
    validate_password_policy(password)
    return await anyio.to_thread.run_sync(_hash_sync, password)


async def verify_password(password: str, password_hash: str) -> bool:
    return await anyio.to_thread.run_sync(_verify_sync, password, password_hash)


async def password_needs_rehash(password_hash: str) -> bool:
    return await anyio.to_thread.run_sync(_needs_rehash_sync, password_hash)
