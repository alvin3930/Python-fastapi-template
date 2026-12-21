from pathlib import Path

from app.services.runtime.memory_store import MemoryStore


def test_memory_store_ttl_and_checkpoint(tmp_path: Path) -> None:
    store = MemoryStore()
    original = {"value": 42}
    store.set("answer", original)
    original["value"] = -1
    returned = store.get("answer")
    returned["value"] = -2
    assert store.get("answer") == {"value": 42}
    store.set("temporary", "x", ttl_seconds=60)
    assert store.get("answer") == {"value": 42}
    path = tmp_path / "state.json"
    assert store.checkpoint(path) == 2

    restored = MemoryStore()
    assert restored.restore(path) == 2
    assert restored.get("answer") == {"value": 42}


def test_non_finite_ttl_is_rejected() -> None:
    import math

    import pytest

    store = MemoryStore()
    with pytest.raises(ValueError, match="finite"):
        store.set("never-expire-by-nan", "value", ttl_seconds=math.nan)
