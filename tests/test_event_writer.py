from __future__ import annotations

import json
from pathlib import Path

from utils.logger.event_writer import EventWriter


def test_event_writer_drains_queued_records_on_close(tmp_path: Path) -> None:
    writer = EventWriter(tmp_path, max_queue_size=32, flush_interval=0.05)
    writer.start()
    for index in range(100):
        writer.emit({"timestamp": "2026-12-20T00:00:00+00:00", "index": index})
    writer.close(timeout_seconds=2.0)

    path = next(tmp_path.glob("*.ndjson"))
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 100
    assert {item["index"] for item in records} == set(range(100))
