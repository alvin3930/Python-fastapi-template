import pytest
from fastapi import HTTPException

from app.services.auth.rate_limit import SlidingWindowRateLimiter


def test_rate_limiter_enforces_window_and_keeps_storage_bounded() -> None:
    limiter = SlidingWindowRateLimiter(max_keys=128)
    key = limiter.key("login", "127.0.0.1", "person@example.com")
    limiter.enforce(key, limit=2, window_seconds=60)
    limiter.enforce(key, limit=2, window_seconds=60)
    with pytest.raises(HTTPException) as exc:
        limiter.enforce(key, limit=2, window_seconds=60)
    assert exc.value.status_code == 429
    assert "Retry-After" in exc.value.headers

    for index in range(300):
        limiter.enforce(limiter.key("test", "127.0.0.1", str(index)), limit=2, window_seconds=60)
    assert len(limiter._events) <= 128
