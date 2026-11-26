"""Measure how shuffling each feature affects the deployed XGBoost model's PR-AUC."""

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import joblib
import numpy as np
from sklearn.inspection import permutation_importance
from sklearn.metrics import average_precision_score
from threadpoolctl import threadpool_limits

from src.kkbox.contract import FEATURE_COLUMNS
from src.kkbox.train import feature_matrix, load_period


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Use a new report path")
    metadata = json.loads(args.metadata.read_text(encoding="utf-8"))
    if metadata["mode"] != "full" or list(metadata["feature_columns"]) != list(FEATURE_COLUMNS):
        parser.error("Expected full champion metadata with the shared feature schema")
    with duckdb.connect() as db:
        march = load_period(db, (args.features / "**" / "*.parquet").as_posix(), "2017-03")
    if len(march) != 970_960:
        parser.error("Expected full March cohort")
    march = march.sort_values("subscriber_key")
    rng = np.random.default_rng(42)
    subset = march.iloc[rng.choice(len(march), size=30_000, replace=False)]
    x, y = feature_matrix(subset), subset["is_churn"].to_numpy()
    model = joblib.load(args.model)
    with threadpool_limits(limits=2):
        base = average_precision_score(y, model.predict_proba(x)[:, 1])
        result = permutation_importance(model, x, y, scoring="average_precision",
                                        n_repeats=5, random_state=42, n_jobs=1)
    rows = [
        {"feature": name, "mean_ap_drop": float(mean), "std_ap_drop": float(std)}
        for name, mean, std in zip(FEATURE_COLUMNS, result.importances_mean, result.importances_std)
    ]
    report = {
        "analysis": "champion_permutation_importance",
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "model_version": metadata["model_version"],
        "model_name": metadata.get("champion", "KKBoxChurn"),
        "model_sha256": hashlib.sha256(args.model.read_bytes()).hexdigest(),
        "period": "2017-03", "population_rows": len(march), "sample_rows": len(subset),
        "sample_positive_rate": float(np.mean(y)), "seed": 42, "permutations": 5,
        "sample_pr_auc": float(base),
        "features": sorted(rows, key=lambda row: row["mean_ap_drop"], reverse=True),
        "scope": "Importance for model scoring on one held-out subset; not a causal estimate",
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
    print(args.report)


if __name__ == "__main__":
    main()
