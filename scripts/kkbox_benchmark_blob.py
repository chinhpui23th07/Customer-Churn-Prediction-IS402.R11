"""Measure Azure Blob upload/download of a temporary synthetic payload."""

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from azure.storage.blob import BlobClient


def measure(operation):
    started = time.perf_counter()
    value = operation()
    return value, time.perf_counter() - started


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--source-machine", required=True)
    parser.add_argument("--size-mib", type=int, default=16)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--object", default=f"benchmarks/kkbox-{uuid.uuid4().hex}.bin")
    parser.add_argument("--sas-stdin", action="store_true",
                        help="Read a SAS scoped to the benchmark blob from stdin")
    args = parser.parse_args()
    if args.report.exists() or not 1 <= args.size_mib <= 128 or not 1 <= args.repeats <= 10:
        parser.error("Use a new report, 1-128 MiB and 1-10 repeats")
    if not re.fullmatch(r"[a-z0-9]{3,24}", args.account):
        parser.error("Invalid Azure account name")
    if not re.fullmatch(r"benchmarks/kkbox-[0-9a-f]{32}\.bin", args.object):
        parser.error("Use a unique benchmark blob path outside the DVC prefix")
    credential = sys.stdin.readline().strip() if args.sas_stdin else os.getenv("AZURE_STORAGE_KEY")
    if not credential:
        parser.error("Supply a blob SAS on stdin or AZURE_STORAGE_KEY in the shell environment")

    payload = os.urandom(args.size_mib * 1024**2)
    expected_hash = hashlib.sha256(payload).digest()
    started_at = datetime.now(timezone.utc).isoformat()
    trials = []
    try:
        with BlobClient(f"https://{args.account}.blob.core.windows.net",
                        args.container, args.object, credential=credential,
                        connection_timeout=15, read_timeout=60,
                        retry_total=0, logging_enable=False) as blob:
            for _ in range(args.repeats):
                uploaded = False
                trial_failed = False
                try:
                    _, upload = measure(lambda: blob.upload_blob(payload, overwrite=False,
                                                                  max_concurrency=1, timeout=60))
                    uploaded = True
                    data, download = measure(lambda: blob.download_blob(max_concurrency=1,
                                                                         timeout=60).readall())
                    if len(data) != len(payload) or hashlib.sha256(data).digest() != expected_hash:
                        raise ValueError("Downloaded bytes did not match upload")
                    trials.append({"bytes": len(data), "upload_seconds": upload,
                                   "download_seconds": download,
                                   "upload_MBps": len(data) / upload / 1e6,
                                   "download_MBps": len(data) / download / 1e6})
                except Exception:
                    trial_failed = True
                    raise
                finally:
                    try:
                        blob.delete_blob(timeout=60)
                    except Exception as cleanup_exc:
                        if uploaded and not trial_failed and getattr(cleanup_exc, "status_code", None) != 404:
                            raise
    except Exception as exc:
        # SDK exceptions can include signed request URLs. Keep credentials out of logs.
        detail = str(getattr(exc, "message", "")).lower()
        hints = {"signature did not match": "signature mismatch",
                 "not valid in the specified time frame": "signature time window",
                 "signed expiry": "signature expiry",
                 "signed start": "signature start",
                 "required signed": "missing signed field"}
        hint = next((safe for marker, safe in hints.items() if marker in detail), "unspecified")
        parser.exit(1, f"Blob benchmark failed ({type(exc).__name__}, "
                    f"HTTP {getattr(exc, 'status_code', None)}, "
                    f"code {getattr(exc, 'error_code', None)}, hint {hint}). "
                    f"Check benchmark object {args.object} if the upload was interrupted.\n")

    report = {
        "analysis": "azure_blob_transfer_roundtrip",
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_machine": args.source_machine, "storage_account": args.account,
        "container": args.container, "payload": "synthetic bytes; verified SHA-256 each trial",
        "scope": "single-worker HTTPS to/from memory; disk writes excluded",
        "trials": trials,
        "median_upload_MBps": statistics.median(t["upload_MBps"] for t in trials),
        "median_download_MBps": statistics.median(t["download_MBps"] for t in trials),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
