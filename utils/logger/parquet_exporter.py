from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def export_directory(source: Path, destination: Path, *, batch_size: int = 8192) -> int:
    """Convert NDJSON journals in bounded batches to compressed Parquet files."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise SystemExit(
            "Install the optional analytics dependency: uv sync --extra analytics"
        ) from exc

    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    destination.mkdir(parents=True, exist_ok=True)
    schema = pa.schema(
        [
            ("timestamp", pa.string()),
            ("level", pa.string()),
            ("logger", pa.string()),
            ("message", pa.string()),
            ("event", pa.string()),
            ("tag", pa.string()),
            ("request_id", pa.string()),
            ("source_file", pa.string()),
            ("source_line", pa.int64()),
            ("process_id", pa.int64()),
            ("thread_id", pa.int64()),
            ("attributes", pa.string()),
        ]
    )
    exported = 0
    for input_file in sorted(source.glob("*.ndjson")):
        output_file = destination / f"{input_file.stem}.parquet"
        writer = None
        batch: list[dict[str, Any]] = []
        line_number = 0
        try:
            with input_file.open("r", encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    raw = json.loads(line)
                    batch.append(
                        {
                            "timestamp": raw.get("timestamp"),
                            "level": raw.get("level"),
                            "logger": raw.get("logger"),
                            "message": raw.get("message"),
                            "event": raw.get("event"),
                            "tag": raw.get("tag"),
                            "request_id": raw.get("request_id"),
                            "source_file": raw.get("source_file"),
                            "source_line": raw.get("source_line"),
                            "process_id": raw.get("process_id"),
                            "thread_id": raw.get("thread_id"),
                            "attributes": json.dumps(
                                raw.get("attributes") or {},
                                separators=(",", ":"),
                                ensure_ascii=False,
                            ),
                        }
                    )
                    if len(batch) >= batch_size:
                        table = pa.Table.from_pylist(batch, schema=schema)
                        if writer is None:
                            writer = pq.ParquetWriter(
                                output_file, schema, compression="zstd", use_dictionary=True
                            )
                        writer.write_table(table)
                        exported += len(batch)
                        batch.clear()
            if batch:
                table = pa.Table.from_pylist(batch, schema=schema)
                if writer is None:
                    writer = pq.ParquetWriter(
                        output_file, schema, compression="zstd", use_dictionary=True
                    )
                writer.write_table(table)
                exported += len(batch)
        except Exception as exc:
            raise RuntimeError(
                f"Failed to export {input_file} (near line {line_number}): {exc}"
            ) from exc
        finally:
            if writer is not None:
                writer.close()
    return exported


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Batch-convert structured NDJSON events to Parquet"
    )
    parser.add_argument("--source", type=Path, default=Path("./logs/events"))
    parser.add_argument("--destination", type=Path, default=Path("./logs/parquet"))
    args = parser.parse_args()
    count = export_directory(args.source, args.destination)
    print(f"Exported {count} events to {args.destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
