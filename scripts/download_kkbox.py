"""Stream a pinned KKBox release to local/VM storage; never commit raw rows."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_http_session() -> requests.Session:
    """Create a Session configured with exponential backoff retries on transient HTTP errors."""
    retry = Retry(
        total=5,
        connect=5,
        read=5,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _verify_sha256(path: Path, expected_sha: str | None) -> str:
    actual_sha = sha256_file(path)
    if expected_sha and actual_sha.lower() != expected_sha.lower():
        raise RuntimeError(
            f"SHA-256 mismatch for {path.name}: expected {expected_sha}, got {actual_sha}"
        )
    return actual_sha


def _verify_integrity(path: Path, expected_size: int, expected_sha: str | None) -> tuple[str, str]:
    actual_size = path.stat().st_size
    if actual_size != expected_size:
        raise RuntimeError(
            f"Byte-size mismatch for {path.name}: expected {expected_size}, got {actual_size}"
        )
    digest = _verify_sha256(path, expected_sha)
    check_mode = "sha256+bytes" if expected_sha else "bytes_only"
    return digest, check_mode


def copy_file(session: requests.Session, repo: str, revision: str, entry: dict, root: Path) -> dict:
    path = entry["path"]
    expected_size = int(entry["bytes"])
    if expected_size <= 0:
        raise RuntimeError(f"Invalid expected byte size in manifest for {path}")
    expected_sha = entry.get("sha256")
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    if target.exists():
        digest, check_mode = _verify_integrity(target, expected_size, expected_sha)
        return {
            "path": path,
            "bytes": expected_size,
            "sha256": digest,
            "integrity_check": check_mode,
            "status": "existing",
        }
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > expected_size:
        raise RuntimeError(f"Partial file exceeds expected size: {partial}")
    url = f"https://huggingface.co/datasets/{repo}/resolve/{revision}/{quote(path, safe='/=')}"
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with session.get(url, headers=headers, stream=True, timeout=90) as response:
        response.raise_for_status()
        if offset and response.status_code != 206:
            raise RuntimeError(f"Server did not honor resume Range for {path}")
        mode = "ab" if offset else "wb"
        with partial.open(mode) as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    output.write(chunk)
    actual_partial = partial.stat().st_size
    if actual_partial != expected_size:
        if actual_partial > expected_size:
            partial.unlink(missing_ok=True)
        raise RuntimeError(
            f"Incomplete download for {path}: expected {expected_size} bytes, got {actual_partial}"
        )
    try:
        digest, check_mode = _verify_integrity(partial, expected_size, expected_sha)
    except RuntimeError:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(target)
    return {
        "path": path,
        "bytes": expected_size,
        "sha256": digest,
        "integrity_check": check_mode,
        "status": "downloaded",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("docs/experiments/kkbox_parquet_manifest.json"))
    parser.add_argument("--dest", type=Path, default=Path("data/kkbox_raw"))
    parser.add_argument("--scope", choices=["labels", "pilot", "full"], default="labels")
    parser.add_argument("--report", type=Path, default=Path("docs/experiments/kkbox_download_report.json"))
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if manifest.get("scope") != "all":
        raise RuntimeError("Full source manifest required")
    pilot_paths = {
        "member/data.parquet",
        "subscription_transaction/part=0/data.parquet",
        "listening_day/source_version=v1/activity_month=201701/data.parquet",
        "listening_day/source_version=v1/activity_month=201702/data.parquet",
    }
    entries = [
        entry for entry in manifest["files"]
        if args.scope == "full" or entry["path"].startswith("churn_label/")
        or (args.scope == "pilot" and entry["path"] in pilot_paths)
    ]
    required = sum(entry["bytes"] for entry in entries)
    args.dest.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(args.dest).free
    if free < required + 10 * 1024**3:
        raise RuntimeError(f"Need {required:,} bytes plus 10 GiB free disk reserve")
    completed = []
    with build_http_session() as session:
        for index, entry in enumerate(entries, 1):
            result = copy_file(session, manifest["dataset"], manifest["revision_sha"], entry, args.dest)
            completed.append(result)
            print(f"[{index}/{len(entries)}] {result['status']}: {result['path']}", flush=True)
    check_modes = {result["integrity_check"] for result in completed}
    integrity_summary = next(iter(check_modes)) if len(check_modes) == 1 else ("mixed" if check_modes else "none")
    report = {
        "dataset": manifest["dataset"],
        "revision_sha": manifest["revision_sha"],
        "scope": args.scope,
        "integrity_check": integrity_summary,
        "file_count": len(completed),
        "bytes": sum(result["bytes"] for result in completed),
        "files": completed,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Report: {args.report}")


if __name__ == "__main__":
    main()
