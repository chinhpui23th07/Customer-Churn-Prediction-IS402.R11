"""A new labelled month is one line in periods.json: the pipeline re-targets itself and the gate decides.

The real dataset only has the 2017-02 and 2017-03 label periods, so the "new month" loop is proven on
synthetic periods with the real train.py, MLflow registry and promotion gate.
"""

import json
import sys

import mlflow
import numpy as np
import pandas as pd
import pytest
from mlflow.tracking import MlflowClient

from scripts.kkbox_simulate_new_period import simulate_period
from src.kkbox import monitor, train
from src.kkbox.contract import ALLOWED_CUTOFFS, FEATURE_COLUMNS, WINDOWS, load_windows, period_roles


def test_simulated_month_drifts_enough_to_alert_and_keeps_keys_unique():
    rng = np.random.default_rng(0)
    rows = 600
    real = pd.DataFrame({name: rng.integers(0, 30, rows).astype(float) for name in FEATURE_COLUMNS})
    real["listening_secs_30d"] = rng.uniform(1e4, 2e5, rows)
    real["last_auto_renew"] = 1.0
    real["is_churn"] = (rng.random(rows) < 0.08).astype("int32")
    real["subscriber_key"] = [str(index) for index in range(rows)]
    april = simulate_period(real, "2017-04-sim", "2017-03-31", seed=4)
    assert len(april) == rows and april["subscriber_key"].is_unique
    assert april["subscriber_key"].str.endswith("-2017-04-sim").all()
    assert (april["is_churn"] >= real["is_churn"]).all() and april["is_churn"].mean() > real["is_churn"].mean()
    reference = {name: real[name].to_numpy(dtype=float) for name in FEATURE_COLUMNS}
    events = [{"event": "prediction", "mode": "historical_replay", "model_version": "1", "prediction": 0,
               "features": {name: float(getattr(row, name)) for name in FEATURE_COLUMNS}}
              for row in april.itertuples(index=False)]
    report = monitor.summarize(events, reference, max_p95_ms=1000, max_error_rate=0.02,
                               min_drift_samples=200, drift_min_features=3)
    assert report["retrain_recommended"] and report["alerts"]


def test_real_config_keeps_february_train_and_march_test():
    """Guards the reported numbers: with the two real periods nothing about the split changes."""
    assert period_roles() == {"train": "2017-02", "test": "2017-03"}
    assert ALLOWED_CUTOFFS == {"2017-01-31", "2017-02-28"}
    assert {period: window["label_rows"] for period, window in WINDOWS.items()} == {
        "2017-02": 992_931, "2017-03": 970_960}


def test_roles_follow_the_newest_periods():
    three = {"2017-02": {}, "2017-04": {}, "2017-03": {}}  # order in the file does not matter
    assert period_roles(three) == {"train": "2017-03", "test": "2017-04"}
    with pytest.raises(ValueError):
        period_roles({"2017-02": {}})


def synthetic_period(root, period, rows, signal, seed):
    """Churn driven by one feature; changing `signal` between periods is concept drift."""
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame({name: rng.normal(0, 1, rows).astype("float32") for name in FEATURE_COLUMNS})
    frame["is_churn"] = (frame[signal] + rng.normal(0, 0.5, rows) > 1.0).astype("int8")
    frame["subscriber_key"] = [f"{period}-{index}" for index in range(rows)]
    folder = root / f"label_period={period}"
    folder.mkdir(parents=True)
    frame.to_parquet(folder / "part.parquet", index=False)
    return {"source": f"synthetic_{period}", "cutoff": f"{period}-01", "label_rows": rows}


def run_train(monkeypatch, tmp_path, *extra):
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", [
        "train", "--mode", "full", "--features", str(tmp_path / "features"),
        "--etl-audit", str(tmp_path / "audit.json"), "--output", str(tmp_path / "models"),
        "--report", str(report), *extra])
    train.main()
    return json.loads(report.read_text(encoding="utf-8"))


def test_new_month_is_one_config_line_and_the_gate_decides(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # MLflow writes its artifact store relative to the working directory
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}")
    periods_file = tmp_path / "periods.json"
    monkeypatch.setenv("KKBOX_PERIODS_FILE", str(periods_file))
    (tmp_path / "audit.json").write_text(json.dumps(
        {"status": "full_cohort", "complete_source": True, "source_revision_sha": "synthetic"}), encoding="utf-8")
    features = tmp_path / "features"
    rows = 1500
    # In 2030-02 the churn driver changes, so a model trained on 2030-01 goes stale.
    windows = {"2030-01": synthetic_period(features, "2030-01", rows, FEATURE_COLUMNS[0], 1),
               "2030-02": synthetic_period(features, "2030-02", rows, FEATURE_COLUMNS[1], 2)}
    newer = synthetic_period(features, "2030-03", rows, FEATURE_COLUMNS[1], 3)
    client = MlflowClient()
    try:
        # Round 1: two periods registered -> train on 2030-01, test on 2030-02, first champion.
        periods_file.write_text(json.dumps(windows), encoding="utf-8")
        first = run_train(monkeypatch, tmp_path)
        assert (first["train_period"], first["test_period"]) == ("2030-01", "2030-02")
        assert first["promotion"]["decision"] == "promoted" and first["promotion"]["reason"] == "no_champion_yet"
        champion_v1 = first["model_version"]

        # "New month arrives": one line added to the period file, no code edited.
        windows["2030-03"] = newer
        periods_file.write_text(json.dumps(windows), encoding="utf-8")
        assert period_roles(load_windows()) == {"train": "2030-02", "test": "2030-03"}

        # Round 2: an impossible bar shows the gate keeping the champion and serving it unchanged.
        kept = run_train(monkeypatch, tmp_path, "--min-gain", "1.0")
        assert (kept["train_period"], kept["test_period"]) == ("2030-02", "2030-03")
        assert kept["promotion"]["decision"] == "rejected"
        assert kept["model_version"] == champion_v1
        assert str(client.get_model_version_by_alias("KKBoxChurn", "champion").version) == champion_v1
        rejected = client.get_model_version("KKBoxChurn", kept["promotion"]["candidate_version"])
        assert rejected.tags["promotion"] == "rejected"

        # Round 3: same command, normal gate. The stale champion is re-scored on 2030-02 validation rows
        # it never saw; the candidate that learned the new driver beats it and takes the alias.
        updated = run_train(monkeypatch, tmp_path)
        promotion = updated["promotion"]
        assert promotion["decision"] == "promoted" and promotion["reason"] == "candidate_meets_champion"
        assert promotion["previous_champion_version"] == champion_v1
        assert promotion["candidate_validation_pr_auc"] > promotion["previous_champion_validation_pr_auc"]
        assert str(client.get_model_version_by_alias("KKBoxChurn", "champion").version) == updated["model_version"]
    finally:
        mlflow.set_tracking_uri(None)
