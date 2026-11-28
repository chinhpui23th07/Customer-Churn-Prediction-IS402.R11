"""Build the aggregate KKBox dashboard and an interactive Evidently report."""

from __future__ import annotations

import argparse
import json
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import numpy as np
from evidently import DataDefinition, Dataset, Report
from evidently.presets import DataDriftPreset

from src.kkbox.contract import FEATURE_COLUMNS, FEATURE_VERSION, period_roles
from src.kkbox.drift import compare_feature, load_period

_ROLES = period_roles()
REFERENCE_PERIOD = _ROLES["train"]
CURRENT_PERIOD = _ROLES["test"]
CHART_CUTS = {
    "txn_count_30d": (1, 2, 3, 4, 6, 11),
    "paid_amount_30d": (1, 50, 100, 150, 200, 300, 500, 1000),
}


def distribution(reference, current, cuts: tuple[int, ...]) -> list[dict]:
    edges = [-np.inf, *cuts, np.inf]
    shares = []
    for series in (reference, current):
        values = np.asarray(series, dtype=float)
        values = values[np.isfinite(values)]
        counts = np.histogram(values, bins=edges)[0]
        shares.append(counts / len(values) if len(values) else np.zeros(len(counts)))
    return [
        {
            "lower": None if index == 0 else cuts[index - 1],
            "upper": cuts[index] if index < len(cuts) else None,
            "reference_share": round(float(ref), 6),
            "current_share": round(float(cur), 6),
        }
        for index, (ref, cur) in enumerate(zip(*shares))
    ]


def model_evaluation(audit: dict, model: dict) -> dict:
    expected_mode = "full" if audit["status"] == "full_cohort" else "pilot"
    if (
        model["mode"] != expected_mode
        or model["source_revision_sha"] != audit["source_revision_sha"]
        or model["feature_version"] != FEATURE_VERSION
        or model["feature_columns"] != FEATURE_COLUMNS
        or model["test_rows"] != audit["windows"][CURRENT_PERIOD]["rows"]
    ):
        raise ValueError("ETL audit and model report do not describe the same cohort")
    matrix = model["test"]["confusion_matrix"]
    (tn, fp), (fn, tp) = matrix
    if min(tn, fp, fn, tp) < 0 or tn + fp + fn + tp != model["test_rows"]:
        raise ValueError("Confusion matrix counts do not match the test cohort")
    return {
        "period": CURRENT_PERIOD,
        "model": model["model"],
        "model_version": str(model["model_version"]),
        "test_rows": model["test_rows"],
        "threshold": model["classification_threshold"],
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "recall": tp / (tp + fn) if tp + fn else 0.0,
        "confusion_matrix": matrix,
    }


def build_report(features: Path, audit: dict, model: dict, output: Path) -> None:
    evaluation = model_evaluation(audit, model)
    pattern = str(features / "**" / "*.parquet")
    with duckdb.connect() as connection:
        reference = load_period(connection, pattern, REFERENCE_PERIOD, 100_000)
        current = load_period(connection, pattern, CURRENT_PERIOD, 100_000)
    for period, frame in ((REFERENCE_PERIOD, reference), (CURRENT_PERIOD, current)):
        expected = min(100_000, audit["windows"][period]["rows"])
        if len(frame) != expected or expected < 100:
            raise ValueError(f"Feature sample for {period} does not match the ETL audit")

    feature_results = {
        name: compare_feature(reference[name].to_numpy(), current[name].to_numpy())
        for name in FEATURE_COLUMNS
    }
    report = {
        "mode": model["mode"],
        "feature_version": FEATURE_VERSION,
        "reference_period": REFERENCE_PERIOD,
        "current_period": CURRENT_PERIOD,
        "reference_rows": len(reference),
        "current_rows": len(current),
        "flagged_features": [name for name, metrics in feature_results.items() if metrics["drift_flag"]],
        "features": feature_results,
        "distributions": {
            name: distribution(reference[name], current[name], cuts) for name, cuts in CHART_CUTS.items()
        },
        "evaluation": evaluation,
        "evidently_version": version("evidently"),
    }

    # The input projection contains only model features, omitting IDs and churn labels.
    # This is a separate diagnostic panel. The main dashboard retains KKBox's flag rule.
    binary_columns = ["last_auto_renew", "has_txn_history", "has_listening_history"]
    definition = DataDefinition(
        numerical_columns=[name for name in FEATURE_COLUMNS if name not in binary_columns],
        categorical_columns=binary_columns,
    )
    reference_data = Dataset.from_pandas(reference.astype(float), data_definition=definition)
    current_data = Dataset.from_pandas(current.astype(float), data_definition=definition)
    evidently = Report([DataDriftPreset(method="psi", threshold=0.2)]).run(current_data, reference_data)
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temporary_dir:
        staging = Path(temporary_dir)
        evidently.save_html(str(staging / "evidently.html"))
        (staging / "summary.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        for filename in ("evidently.html", "summary.json"):
            (staging / filename).replace(output / filename)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, default=Path("data/kkbox_processed/features"))
    parser.add_argument("--audit", type=Path, default=Path("docs/experiments/kkbox_etl_audit.json"))
    parser.add_argument("--model-report", type=Path, default=Path("docs/experiments/kkbox_model_report.json"))
    parser.add_argument("--output", type=Path, default=Path("data/kkbox_processed/drift_web"))
    parser.add_argument("--require-full", action="store_true")
    args = parser.parse_args()
    audit = json.loads(args.audit.read_text(encoding="utf-8"))
    if args.require_full and (audit["status"] != "full_cohort" or not audit["complete_source"]):
        parser.error("A full-source ETL audit is required")
    model = json.loads(args.model_report.read_text(encoding="utf-8"))
    build_report(args.features, audit, model, args.output)
    print(f"Drift dashboard generated in {args.output}")


if __name__ == "__main__":
    main()
