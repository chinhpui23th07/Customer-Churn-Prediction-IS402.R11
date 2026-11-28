"""Check recent API traffic: latency, error rate, and drift of served features against training data."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from src.kkbox.contract import FEATURE_COLUMNS, period_roles
from src.kkbox.drift import compare_feature


def read_events(path: Path, since: float) -> list[dict]:
    if not path.is_file():
        return []
    events = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue  # a line cut by a crash mid-write
            if event.get("ts", 0) >= since:
                events.append(event)
    return events


def summarize(events: list[dict], reference: dict[str, np.ndarray] | None, *, max_p95_ms: float,
              max_error_rate: float, min_drift_samples: int, drift_min_features: int) -> dict:
    requests = [event for event in events if event.get("event") == "request"]
    replays = [event for event in events
               if event.get("event") == "prediction" and event.get("mode") == "historical_replay"]
    latencies = np.array([event["latency_ms"] for event in requests], dtype=float)
    # 4xx is a caller mistake (bad key, unknown ID); only 5xx counts as the service failing.
    errors = sum(event["status"] >= 500 for event in requests)
    by_version: dict[str, int] = {}
    for event in events:
        if event.get("event") == "prediction":
            by_version[str(event["model_version"])] = by_version.get(str(event["model_version"]), 0) + 1
    report = {
        "requests": len(requests), "server_errors": errors,
        "error_rate": round(errors / len(requests), 6) if requests else None,
        "latency_p50_ms": round(float(np.percentile(latencies, 50)), 2) if requests else None,
        "latency_p95_ms": round(float(np.percentile(latencies, 95)), 2) if requests else None,
        "predictions_by_model_version": by_version,
        "replay_predictions": len(replays),
        "positive_rate": round(float(np.mean([event["prediction"] for event in replays])), 6)
        if replays else None,
        "drift": None, "alerts": [], "retrain_recommended": False,
    }
    if requests and report["latency_p95_ms"] > max_p95_ms:
        report["alerts"].append(f"p95 latency {report['latency_p95_ms']} ms > {max_p95_ms} ms")
    if requests and report["error_rate"] > max_error_rate:
        report["alerts"].append(f"5xx rate {report['error_rate']} > {max_error_rate}")
    if reference is not None and len(replays) >= min_drift_samples:
        features = {}
        for name in FEATURE_COLUMNS:
            current = np.array([np.nan if event["features"][name] is None else event["features"][name]
                                for event in replays], dtype=float)
            features[name] = compare_feature(reference[name], current)
        flagged = [name for name, detail in features.items() if detail["drift_flag"]]
        report["drift"] = {"samples": len(replays), "flagged_features": flagged, "features": features}
        report["retrain_recommended"] = len(flagged) >= drift_min_features
        if report["retrain_recommended"]:
            # Failing the job is what makes GitHub email a person, who checks the data before any retrain.
            report["alerts"].append(f"drift on {len(flagged)} features: {', '.join(flagged)}")
    return report


def reference_period_for(model_metadata: Path) -> str:
    """Compare served traffic with the period the serving model learned from, not just the newest one."""
    if model_metadata.exists():
        period = json.loads(model_metadata.read_text(encoding="utf-8")).get("train_period")
        if period:
            return period
    return period_roles()["train"]  # metadata written before periods were recorded


def load_reference(features_dir: Path, period: str, cap: int) -> dict[str, np.ndarray] | None:
    import duckdb
    from src.kkbox.drift import load_period

    pattern = str(features_dir / "**" / "*.parquet")
    if not any(features_dir.glob("**/*.parquet")):
        return None
    frame = load_period(duckdb.connect(), pattern, period, cap)
    return {name: frame[name].to_numpy(dtype=float) for name in FEATURE_COLUMNS}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=Path("data/kkbox_logs/api_events.jsonl"))
    parser.add_argument("--features", type=Path, default=Path("data/kkbox_processed/features"))
    parser.add_argument("--reference-period", default=None,
                        help="Label period the champion trained on (default: read from --model-metadata)")
    parser.add_argument("--model-metadata", type=Path, default=Path("data/kkbox_models/model_metadata.json"))
    parser.add_argument("--reference-cap", type=int, default=100_000)
    parser.add_argument("--window-hours", type=float, default=24)
    parser.add_argument("--max-p95-ms", type=float, default=1000)
    parser.add_argument("--max-error-rate", type=float, default=0.02)
    parser.add_argument("--min-drift-samples", type=int, default=200,
                        help="PSI on fewer served rows is mostly noise")
    parser.add_argument("--drift-min-features", type=int, default=3)
    parser.add_argument("--report", type=Path, default=Path("docs/experiments/kkbox_monitor_report.json"))
    args = parser.parse_args()

    reference_period = args.reference_period or reference_period_for(args.model_metadata)
    events = read_events(args.log, time.time() - args.window_hours * 3600)
    report = summarize(events, load_reference(args.features, reference_period, args.reference_cap),
                       max_p95_ms=args.max_p95_ms, max_error_rate=args.max_error_rate,
                       min_drift_samples=args.min_drift_samples,
                       drift_min_features=args.drift_min_features)
    report = {"window_hours": args.window_hours, "generated_at": round(time.time()),
              "reference_period": reference_period, **report}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "drift"}, indent=2))
    if report["drift"]:
        print("Drift flagged:", report["drift"]["flagged_features"])
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(f"retrain_recommended={str(report['retrain_recommended']).lower()}\n")
    sys.exit(1 if report["alerts"] else 0)  # a failed scheduled job is the alert (GitHub emails it)


if __name__ == "__main__":
    main()
