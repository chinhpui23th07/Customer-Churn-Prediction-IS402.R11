"""Compare Parquet codecs and column projection on the same KKBox snapshots."""

import argparse
import json
import platform
import statistics
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import pyarrow.dataset as ds
import pyarrow.parquet as pq

from src.kkbox.contract import FEATURE_COLUMNS


def measure(operation):
    start = time.perf_counter()
    result = operation()
    return result, round(time.perf_counter() - start, 6)


def stored_column_bytes(path, columns):
    metadata = pq.ParquetFile(path).metadata
    return sum(
        group.column(i).total_compressed_size
        for group in (metadata.row_group(i) for i in range(metadata.num_row_groups))
        for i in range(group.num_columns)
        if columns is None or group.column(i).path_in_schema in columns
    )


def benchmark(source, directory, repeats):
    paths = sorted(source.rglob("*.parquet"))
    if not paths:
        raise ValueError("No feature Parquet files found")
    table = ds.dataset([str(path) for path in paths], format="parquet",
                       partitioning="hive", partition_base_dir=str(source)).to_table()
    projection = list(FEATURE_COLUMNS)
    expected = table.select(projection).combine_chunks()
    variants = {codec: {"write_seconds": [], "read_all_seconds": [],
                        "read_projected_seconds": [], "file_bytes": []}
                for codec in ("snappy", "zstd")}

    for trial in range(repeats):
        codecs = ("snappy", "zstd") if trial % 2 == 0 else ("zstd", "snappy")
        for codec in codecs:
            path = directory / (codec + ".parquet")
            stats = variants[codec]
            _, seconds = measure(lambda: pq.write_table(table, path, compression=codec,
                                                        row_group_size=131_072))
            stats["write_seconds"].append(seconds)
            stats["file_bytes"].append(path.stat().st_size)
            for columns in ([None, projection] if trial % 2 == 0 else [projection, None]):
                result, seconds = measure(lambda: pq.read_table(path, columns=columns,
                                                                use_threads=False))
                if columns is None:
                    if not result.equals(table):
                        raise ValueError(f"Round-trip mismatch for {codec}")
                    stats["read_all_seconds"].append(seconds)
                else:
                    if not result.equals(expected):
                        raise ValueError(f"Projection mismatch for {codec}")
                    stats["read_projected_seconds"].append(seconds)
            stats["all_column_compressed_bytes"] = stored_column_bytes(path, None)
            stats["projected_column_compressed_bytes"] = stored_column_bytes(path, projection)
            path.unlink()

    for stats in variants.values():
        stats["medians"] = {key: statistics.median(stats[key]) for key in
                            ("file_bytes", "write_seconds", "read_all_seconds",
                             "read_projected_seconds")}
    return {"input_files": len(paths), "input_bytes": sum(p.stat().st_size for p in paths),
            "rows": len(table), "stored_columns": table.column_names,
            "projected_columns": projection, "variants": variants}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--machine", required=True)
    parser.add_argument("--scope", choices=("full", "pilot"), required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.report.exists() or args.repeats < 1:
        parser.error("Use a new report path and at least one repeat")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="kkbox-parquet-", dir=args.report.parent) as scratch:
        result = benchmark(args.features, Path(scratch), args.repeats)
    if (args.scope == "full") != (result["rows"] == 1_963_891):
        parser.error("Mode does not match the full snapshot row count")
    report = {
        "analysis": "parquet_codec_and_projection_ab",
        "scope": args.scope, "machine": args.machine, "platform": platform.platform(),
        "started_at_utc": started, "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "repeats": args.repeats,
        "cache": "warm or uncontrolled, reads immediately after writes; order alternated",
        "bytes_note": "Footer compressed column sizes; not physical disk I/O counters",
        "write_note": "Wall time to encode and write; no fsync or cold cache drop",
        **result,
    }
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
    print(json.dumps({codec: stats["medians"] for codec, stats in result["variants"].items()}, indent=2))
    print(args.report)


if __name__ == "__main__":
    main()
