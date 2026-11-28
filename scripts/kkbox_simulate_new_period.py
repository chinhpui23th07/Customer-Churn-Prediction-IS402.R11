"""Replay the post-deploy loop on real KKBox snapshots plus SIMULATED later months.

The public KKBox data stops at the 2017-03 label period, so April/May do not exist. This script builds
them from real 2017-03 snapshots with a deliberate behaviour shift (less listening, more cancels, auto-renew
switched off) and a rule-based label. It proves the mechanism only, not real model quality:

  round 1  real 2017-02 + 2017-03            -> train.py --mode full -> champion v1 in MLflow
  drift    simulated April served traffic    -> monitor.py fails (the job that emails a person)
  labels   register 2017-04-sim, 2017-05-sim -> same train.py command -> gate keeps or replaces champion

Everything lands in --out (default scratch/, git-ignored); the real periods.json and data are untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from src.kkbox.contract import FEATURE_COLUMNS

REPO = Path(__file__).resolve().parents[1]


def simulate_period(base: pd.DataFrame, period: str, cutoff: str, seed: int) -> pd.DataFrame:
    """Shift real snapshots toward disengagement; churn follows the shifted behaviour (rule-based label)."""
    rng = np.random.default_rng(seed)
    frame = base.copy()
    rows = len(frame)
    frame["listening_secs_30d"] = frame["listening_secs_30d"] * rng.uniform(0.2, 0.6, rows)
    frame["active_days_30d"] = np.floor(frame["active_days_30d"] * rng.uniform(0.3, 0.7, rows))
    frame["days_since_last_listen"] = frame["days_since_last_listen"] + rng.integers(5, 25, rows)
    quitting = rng.random(rows) < 0.30
    frame.loc[quitting, "cancel_count_90d"] = frame.loc[quitting, "cancel_count_90d"] + 1
    frame.loc[quitting, "last_auto_renew"] = 0
    # Rule-based label (the simulated concept): cancelled with auto-renew off usually leaves; the real
    # March outcome is kept for everyone else.
    leaves = quitting & (rng.random(rows) < 0.8)
    frame["is_churn"] = (frame["is_churn"].astype(bool) | leaves).astype("int32")
    frame["subscriber_key"] = frame["subscriber_key"].astype(str) + f"-{period}"
    frame["as_of_date"] = cutoff
    frame["snapshot_key"] = frame["subscriber_key"] + "|" + cutoff
    return frame


def write_period(features: Path, period: str, frame: pd.DataFrame) -> None:
    folder = features / f"label_period={period}"
    folder.mkdir(parents=True, exist_ok=True)
    frame.drop(columns=["label_period"], errors="ignore").to_parquet(folder / "part.parquet", index=False)


def run(step: str, args: list[str], env: dict, cwd: Path) -> int:
    print(f"\n=== {step} ===\n$ python {' '.join(args)}", flush=True)
    return subprocess.run([sys.executable, *args], env=env, cwd=cwd).returncode


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--features", type=Path, default=REPO / "data/kkbox_processed/pilot_features",
                        help="Real KKBox snapshots with label_period=2017-02 and 2017-03")
    parser.add_argument("--out", type=Path, default=REPO / "scratch/kkbox_new_period_demo")
    args = parser.parse_args()

    out = args.out.resolve()
    if out.exists():
        shutil.rmtree(out)
    features = out / "features"
    models = out / "models"
    periods_file = out / "periods.json"
    connection = duckdb.connect()
    real = connection.execute(
        "SELECT * FROM read_parquet(?, hive_partitioning=true)",
        [str(args.features / "**" / "*.parquet")]).fetchdf()
    windows = {}
    for period, cutoff in (("2017-02", "2017-01-31"), ("2017-03", "2017-02-28")):
        frame = real[real["label_period"] == period]
        write_period(features, period, frame)
        windows[period] = {"source": "real", "cutoff": cutoff, "label_rows": len(frame)}
    periods_file.write_text(json.dumps(windows, indent=2), encoding="utf-8")
    (out / "audit.json").write_text(json.dumps({
        # train.py --mode full insists on a full-cohort audit; this demo marks itself as a simulation instead.
        "status": "full_cohort", "complete_source": True,
        "source_revision_sha": "pilot-sample-1-in-1000+simulated-2017-04-05", "simulation": True,
    }, indent=2), encoding="utf-8")

    env = {**os.environ, "PYTHONPATH": str(REPO), "KKBOX_PERIODS_FILE": str(periods_file),
           "MLFLOW_TRACKING_URI": f"sqlite:///{(out / 'mlflow.db').as_posix()}", "MLFLOW_DISABLE_AGENT_HINT": "1"}
    train_args = ["-m", "src.kkbox.train", "--mode", "full", "--features", str(features),
                  "--etl-audit", str(out / "audit.json"), "--output", str(models)]

    if run("Round 1: real Feb + Mar -> first champion", [*train_args, "--report", str(out / "round1_model_report.json")],
           env, out):
        raise SystemExit("round 1 training failed")
    round1 = json.loads((out / "round1_model_report.json").read_text(encoding="utf-8"))

    # Simulated April arrives as served traffic: same JSON lines the API writes for historical lookups.
    march = real[real["label_period"] == "2017-03"].reset_index(drop=True)
    april = simulate_period(march, "2017-04-sim", "2017-03-31", seed=4)
    log = out / "api_events.jsonl"
    with log.open("w", encoding="utf-8") as handle:
        now = time.time()
        for row in april.itertuples(index=False):
            values = {name: None if pd.isna(getattr(row, name)) else float(getattr(row, name)) for name in FEATURE_COLUMNS}
            handle.write(json.dumps({"ts": now, "event": "request", "path": "/v1/predictions", "status": 200,
                                     "latency_ms": 40.0, "model_version": round1["model_version"]}) + "\n")
            handle.write(json.dumps({"ts": now, "event": "prediction", "mode": "historical_replay",
                                     "model_version": round1["model_version"], "prediction": 0,
                                     "features": values}) + "\n")
    monitor_exit = run("Drift: monitor reads 24 h of simulated April traffic",
                       ["-m", "src.kkbox.monitor", "--log", str(log), "--features", str(features),
                        "--model-metadata", str(models / "model_metadata.json"),
                        "--report", str(out / "monitor_report.json")], env, out)

    # A person checks the report, the April labels arrive, and May is the next holdout month.
    may = simulate_period(march, "2017-05-sim", "2017-04-30", seed=5)
    for period, cutoff, frame in (("2017-04-sim", "2017-03-31", april), ("2017-05-sim", "2017-04-30", may)):
        write_period(features, period, frame)
        windows[period] = {"source": "simulated", "cutoff": cutoff, "label_rows": len(frame)}
    periods_file.write_text(json.dumps(windows, indent=2), encoding="utf-8")
    if run("Round 2: two lines added to periods.json, same command", [*train_args, "--report",
           str(out / "round2_model_report.json")], env, out):
        raise SystemExit("round 2 training failed")
    round2 = json.loads((out / "round2_model_report.json").read_text(encoding="utf-8"))
    monitor = json.loads((out / "monitor_report.json").read_text(encoding="utf-8"))

    from mlflow.tracking import MlflowClient
    import mlflow
    mlflow.set_tracking_uri(env["MLFLOW_TRACKING_URI"])
    client = MlflowClient()
    registry = [{"version": str(v.version), "promotion": v.tags.get("promotion"),
                 "promotion_reason": v.tags.get("promotion_reason")}
                for v in sorted(client.search_model_versions("name='KKBoxChurn'"), key=lambda v: int(v.version))]
    summary = {
        "warning": "2017-04-sim and 2017-05-sim are simulated from real 2017-03 snapshots with rule-based labels; "
                   "this proves the mechanism, not model quality.",
        "real_rows": {period: windows[period]["label_rows"] for period in ("2017-02", "2017-03")},
        "round1": {key: round1[key] for key in ("train_period", "test_period", "model", "model_version")}
                  | {"promotion": round1["promotion"], "test_pr_auc": round1["test"]["pr_auc"]},
        "monitor": {"exit_code": monitor_exit, "reference_period": monitor["reference_period"],
                    "alerts": monitor["alerts"], "retrain_recommended": monitor["retrain_recommended"],
                    "flagged_features": monitor["drift"]["flagged_features"] if monitor["drift"] else []},
        "round2": {key: round2[key] for key in ("train_period", "test_period", "model", "model_version")}
                  | {"promotion": round2["promotion"], "test_pr_auc": round2["test"]["pr_auc"]},
        "champion_alias": str(client.get_model_version_by_alias("KKBoxChurn", "champion").version),
        "registry": registry,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print("\n=== Summary ===\n" + json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
