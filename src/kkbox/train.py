"""Train KKBox churn models on cutoff-safe snapshots and track them in MLflow."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

import duckdb
import joblib
import mlflow
import mlflow.sklearn
import numpy as np
from mlflow.exceptions import MlflowException
from mlflow.tracking import MlflowClient
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score, confusion_matrix, f1_score, precision_recall_curve,
    roc_auc_score,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBClassifier

from src.kkbox.contract import FEATURE_COLUMNS, FEATURE_VERSION


def load_period(connection: duckdb.DuckDBPyConnection, pattern: str, period: str):
    columns = ", ".join(["subscriber_key", "is_churn", *FEATURE_COLUMNS])
    return connection.execute(
        f"SELECT {columns} FROM read_parquet(?, hive_partitioning=true) WHERE label_period = ?",
        [pattern, period],
    ).fetchdf()


def feature_matrix(frame):
    return frame[FEATURE_COLUMNS].to_numpy(dtype=np.float32, copy=True)


def metrics(y, probabilities, threshold: float) -> dict:
    predictions = (probabilities >= threshold).astype(np.int8)
    matrix = confusion_matrix(y, predictions, labels=[0, 1])
    true_positive = int(matrix[1, 1])
    false_positive = int(matrix[0, 1])
    false_negative = int(matrix[1, 0])
    return {
        "roc_auc": round(float(roc_auc_score(y, probabilities)), 6),
        "pr_auc": round(float(average_precision_score(y, probabilities)), 6),
        "positive_rate": round(float(np.mean(y)), 6),
        "precision": round(true_positive / max(true_positive + false_positive, 1), 6),
        "recall": round(true_positive / max(true_positive + false_negative, 1), 6),
        "f1": round(float(f1_score(y, predictions)), 6),
        "confusion_matrix": matrix.tolist(),
    }


def pr_curve_points(y, probabilities, max_points: int = 201) -> dict:
    """Downsample only the plotted curve; PR-AUC still uses all predictions."""
    precision, recall, _ = precision_recall_curve(y, probabilities)
    indexes = np.unique(np.linspace(0, len(precision) - 1,
                                   min(max_points, len(precision)), dtype=int))
    return {
        "recall": [round(float(recall[index]), 6) for index in indexes],
        "precision": [round(float(precision[index]), 6) for index in indexes],
        "display_points": int(len(indexes)),
        "source_points": int(len(precision)),
    }


def f1_threshold(y, probabilities) -> float:
    precision, recall, thresholds = precision_recall_curve(y, probabilities)
    scores = 2 * precision[:-1] * recall[:-1] / np.maximum(precision[:-1] + recall[:-1], 1e-12)
    return float(thresholds[int(np.argmax(scores))])


def current_champion(client: MlflowClient) -> dict | None:
    """Load the model serving now, or None when no champion alias exists yet."""
    try:
        version = client.get_model_version_by_alias("KKBoxChurn", "champion")
    except MlflowException:
        return None
    tags = version.tags or {}
    champion = {"version": str(version.version), "run_id": version.run_id,
                "feature_version": tags.get("feature_version")}
    if champion["feature_version"] != FEATURE_VERSION:
        return champion  # the API refuses this model anyway, so there is nothing to compare
    champion.update(
        name=client.get_run(version.run_id).data.params.get("algorithm", "unknown"),
        pipeline=mlflow.sklearn.load_model(f"models:/KKBoxChurn/{version.version}"),
        threshold=float(tags["classification_threshold"]),
        risk_medium=float(tags["risk_medium_threshold"]),
        risk_high=float(tags["risk_high_threshold"]))
    return champion


def promotion_decision(candidate_pr_auc: float, champion: dict | None, min_gain: float) -> tuple[str, str]:
    """Promote only when the candidate is at least `min_gain` better on the same validation rows."""
    if champion is None:
        return "promoted", "no_champion_yet"
    if champion["feature_version"] != FEATURE_VERSION:
        return "promoted", "champion_incompatible_with_serving_contract"
    if candidate_pr_auc >= champion["validation_pr_auc"] + min_gain:
        return "promoted", "candidate_meets_champion"
    return "rejected", "candidate_below_champion"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, default=Path("data/kkbox_processed/features"))
    parser.add_argument("--etl-audit", type=Path, default=Path("docs/experiments/kkbox_etl_audit.json"))
    parser.add_argument("--output", type=Path, default=Path("data/kkbox_models"))
    parser.add_argument("--report", type=Path, default=Path("docs/experiments/kkbox_model_report.json"))
    parser.add_argument("--mode", choices=["pilot", "full"], default="pilot")
    parser.add_argument("--min-gain", type=float, default=0.0,
                        help="Validation PR-AUC the candidate must add over the champion to replace it")
    args = parser.parse_args()

    audit = json.loads(args.etl_audit.read_text(encoding="utf-8"))
    if args.mode == "full" and (audit["status"] != "full_cohort" or not audit["complete_source"]):
        parser.error("Full model needs ETL audit proving all 32 files and 7.52 GB input")
    if args.mode == "pilot" and audit["status"] != "pilot":
        parser.error("Pilot mode requires pilot ETL output")
    pattern = str(args.features / "**" / "*.parquet")
    connection = duckdb.connect()
    connection.execute("SET memory_limit='3GB'")
    feb = load_period(connection, pattern, "2017-02")
    mar = load_period(connection, pattern, "2017-03")
    if len(feb) < 100 or len(mar) < 100:
        raise RuntimeError("Too few feature rows for train/test smoke run")
    if args.mode == "full" and (len(feb) != 992_931 or len(mar) != 970_960):
        raise RuntimeError("Full feature row counts do not match official labels")
    validation_mask = np.array([
        int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest(), "big") % 5 == 0
        for key in feb["subscriber_key"].astype(str)
    ])
    x_train = feature_matrix(feb.loc[~validation_mask])
    x_val = feature_matrix(feb.loc[validation_mask])
    x_test = feature_matrix(mar)
    y_train = feb.loc[~validation_mask, "is_churn"].to_numpy(dtype=np.int8)
    y_val = feb.loc[validation_mask, "is_churn"].to_numpy(dtype=np.int8)
    y_test = mar["is_churn"].to_numpy(dtype=np.int8)
    if any(len(np.unique(y)) < 2 for y in (y_train, y_val, y_test)):
        raise RuntimeError("Each split must contain both churn classes")

    args.output.mkdir(parents=True, exist_ok=True)
    tracking_uri = os.getenv("MLFLOW_TRACKING_URI", f"sqlite:///{(args.output / 'mlflow.db').resolve().as_posix()}")
    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_experiment("KKBox_Churn_v1")
    candidates = {
        "logistic_regression": make_pipeline(
            SimpleImputer(strategy="constant", fill_value=-1, keep_empty_features=True),
            StandardScaler(), LogisticRegression(max_iter=500, class_weight="balanced")),
        "xgboost": make_pipeline(
            SimpleImputer(strategy="constant", fill_value=-1, keep_empty_features=True),
            XGBClassifier(n_estimators=180, max_depth=4, learning_rate=0.06,
                          subsample=0.8, colsample_bytree=0.8, tree_method="hist",
                          n_jobs=2, random_state=42, eval_metric="logloss")),
    }
    runs = {}
    for name, pipeline in candidates.items():
        with mlflow.start_run(run_name=f"{args.mode}-{name}") as run:
            mlflow.log_params({"algorithm": name, "mode": args.mode,
                               "feature_version": FEATURE_VERSION,
                               "source_revision": audit["source_revision_sha"]})
            pipeline.fit(x_train, y_train)
            probabilities = pipeline.predict_proba(x_val)[:, 1]
            threshold = f1_threshold(y_val, probabilities)
            val_metrics = metrics(y_val, probabilities, threshold)
            mlflow.log_metrics({f"validation_{key}": value for key, value in val_metrics.items()
                                if isinstance(value, float)})
            model_info = mlflow.sklearn.log_model(
                pipeline, artifact_path="model", serialization_format="cloudpickle")
            runs[name] = {"pipeline": pipeline, "run_id": run.info.run_id,
                          "model_uri": model_info.model_uri,
                          "threshold": threshold, "validation": val_metrics}

    winner_name = max(runs, key=lambda name: runs[name]["validation"]["pr_auc"])
    winner = runs[winner_name]
    candidate_val = winner["pipeline"].predict_proba(x_val)[:, 1]
    risk_medium, risk_high = (float(value) for value in np.quantile(candidate_val, [0.5, 0.9]))
    # `serving` is the model the API will load after this run; every artifact below describes it.
    serving = {"name": winner_name, "pipeline": winner["pipeline"], "run_id": winner["run_id"],
               "threshold": winner["threshold"], "risk_medium": risk_medium, "risk_high": risk_high,
               "version": f"pilot-{winner['run_id'][:8]}"}
    promotion = None
    if args.mode == "full":
        client = MlflowClient()
        champion = current_champion(client)
        if champion and "pipeline" in champion:
            # Hash split is fixed per subscriber, so the champion never trained on these rows either.
            champion["validation_pr_auc"] = round(float(average_precision_score(
                y_val, champion["pipeline"].predict_proba(x_val)[:, 1])), 6)
        registered = mlflow.register_model(winner["model_uri"], "KKBoxChurn")
        decision, reason = promotion_decision(winner["validation"]["pr_auc"], champion, args.min_gain)
        version_tags = {
            "feature_version": FEATURE_VERSION,
            "source_revision_sha": audit["source_revision_sha"],
            "classification_threshold": str(winner["threshold"]),
            "risk_medium_threshold": str(risk_medium),
            "risk_high_threshold": str(risk_high),
            "promotion": decision, "promotion_reason": reason,
        }
        for key, value in version_tags.items():
            client.set_model_version_tag("KKBoxChurn", registered.version, key, value)
        promotion = {
            "decision": decision, "reason": reason, "min_gain": args.min_gain,
            "candidate_version": str(registered.version),
            "candidate_validation_pr_auc": winner["validation"]["pr_auc"],
            "previous_champion_version": champion["version"] if champion else None,
            "previous_champion_validation_pr_auc": champion.get("validation_pr_auc") if champion else None,
        }
        if decision == "promoted":
            client.set_registered_model_alias("KKBoxChurn", "champion", registered.version)
            serving["version"] = str(registered.version)
        else:
            serving = {key: champion[key] for key in
                       ("name", "pipeline", "run_id", "threshold", "risk_medium", "risk_high", "version")}
        print(json.dumps({"promotion": promotion}, indent=2))
    test_probabilities = serving["pipeline"].predict_proba(x_test)[:, 1]
    test_metrics = metrics(y_test, test_probabilities, serving["threshold"])
    val_probabilities = serving["pipeline"].predict_proba(x_val)[:, 1]
    artifact_name = "pilot_model.joblib" if args.mode == "pilot" else "champion_model.joblib"
    joblib.dump(serving["pipeline"], args.output / artifact_name)
    report = {
        "mode": args.mode, "model": serving["name"], "model_version": serving["version"],
        "mlflow_run_id": serving["run_id"], "feature_version": FEATURE_VERSION,
        "source_revision_sha": audit["source_revision_sha"],
        "feature_columns": FEATURE_COLUMNS,
        "classification_threshold": serving["threshold"],
        "risk_medium_threshold": serving["risk_medium"], "risk_high_threshold": serving["risk_high"],
        "train_rows": len(y_train), "validation_rows": len(y_val), "test_rows": len(y_test),
        "candidate_validation": {name: run["validation"] for name, run in runs.items()},
        "promotion": promotion,
        "validation_pr_curve": pr_curve_points(y_val, val_probabilities),
        "test": test_metrics,
        "test_pr_curve": pr_curve_points(y_test, test_probabilities),
        "warning": "Pilot metrics are a plumbing smoke test on incomplete source history; do not report as final accuracy."
        if args.mode == "pilot" else None,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.output / "model_metadata.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("mode", "model", "model_version", "train_rows", "validation_rows", "test_rows")}, indent=2))


if __name__ == "__main__":
    main()
