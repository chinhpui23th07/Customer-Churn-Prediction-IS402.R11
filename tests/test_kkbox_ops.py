"""Promotion gate, event log, monitor and rollback: the loop that runs after deploy."""

import json
import urllib.error

import joblib
import mlflow
import mlflow.sklearn
import numpy as np
import pytest
from fastapi.testclient import TestClient
from mlflow.tracking import MlflowClient
from sklearn.linear_model import LogisticRegression

from src.kkbox import api, monitor, rollout
from src.kkbox.contract import FEATURE_COLUMNS, FEATURE_VERSION
from src.kkbox.train import current_champion, promotion_decision


def tiny_model():
    sample = np.vstack([np.zeros(len(FEATURE_COLUMNS)), np.ones(len(FEATURE_COLUMNS))]).astype(np.float32)
    return LogisticRegression().fit(sample, np.array([0, 1]))


def test_promotion_decision_keeps_better_champion():
    champion = {"feature_version": FEATURE_VERSION, "validation_pr_auc": 0.80}
    assert promotion_decision(0.70, None, 0.0) == ("promoted", "no_champion_yet")
    assert promotion_decision(0.81, champion, 0.0)[0] == "promoted"
    assert promotion_decision(0.80, champion, 0.0)[0] == "promoted"
    assert promotion_decision(0.79, champion, 0.0) == ("rejected", "candidate_below_champion")
    assert promotion_decision(0.805, champion, 0.01)[0] == "rejected"
    old_contract = {"feature_version": "old", "validation_pr_auc": 0.99}
    assert promotion_decision(0.10, old_contract, 0.0)[1] == "champion_incompatible_with_serving_contract"


@pytest.fixture
def registry(tmp_path, monkeypatch):
    uri = f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment(experiment_id=mlflow.create_experiment(
        "ops-test", artifact_location=(tmp_path / "artifacts").as_uri()))
    client = MlflowClient()
    versions = []
    for _ in range(2):
        with mlflow.start_run():
            mlflow.log_params({"algorithm": "logistic_regression"})
            info = mlflow.sklearn.log_model(tiny_model(), artifact_path="model")
        version = mlflow.register_model(info.model_uri, "KKBoxChurn").version
        for key, value in {"feature_version": FEATURE_VERSION, "classification_threshold": "0.5",
                           "risk_medium_threshold": "0.3", "risk_high_threshold": "0.7"}.items():
            client.set_model_version_tag("KKBoxChurn", version, key, value)
        versions.append(str(version))
    yield client, versions
    mlflow.set_tracking_uri(None)


def test_current_champion_loads_the_serving_model(registry):
    client, (first, _) = registry
    assert current_champion(client) is None
    client.set_registered_model_alias("KKBoxChurn", "champion", first)
    champion = current_champion(client)
    assert champion["version"] == first and champion["threshold"] == 0.5
    assert champion["pipeline"].predict_proba(np.zeros((1, len(FEATURE_COLUMNS))))[0, 1] < 0.5
    client.set_model_version_tag("KKBoxChurn", first, "feature_version", "old")
    assert "pipeline" not in current_champion(client)


def test_failed_smoke_test_rolls_alias_back(registry, tmp_path, monkeypatch):
    client, (first, second) = registry
    client.set_registered_model_alias("KKBoxChurn", "champion", second)
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"promotion": {
        "decision": "promoted", "candidate_version": second, "previous_champion_version": first}}))
    monkeypatch.setenv("KKBOX_API_KEY", "demo")
    monkeypatch.setenv("KKBOX_ADMIN_API_KEY", "admin")

    def api_down(*_args, **_kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(rollout, "call", api_down)
    monkeypatch.setattr("sys.argv", ["rollout", "--report", str(report)])
    with pytest.raises(SystemExit) as exit_code:
        rollout.main()
    assert exit_code.value.code == 1
    assert str(client.get_model_version_by_alias("KKBoxChurn", "champion").version) == first
    assert client.get_model_version("KKBoxChurn", second).tags["promotion"] == "rolled_back"


def test_rejected_candidate_needs_no_rollout(tmp_path, monkeypatch, capsys):
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"promotion": {"decision": "rejected"}}))
    monkeypatch.setattr("sys.argv", ["rollout", "--report", str(report)])
    rollout.main()
    assert "KEPT_CHAMPION" in capsys.readouterr().out


def test_smoke_test_accepts_matching_version(monkeypatch):
    answers = {"/v1/model/reload": {"model_version": "7"}, "/health": {"status": "ready", "model_version": "7"},
               "/v1/predictions/manual": {"model_version": "7", "churn_probability": 0.2}}
    monkeypatch.setattr(rollout, "call", lambda _url, path, *_args: answers[path])
    assert rollout.smoke_test("http://api", "7", "admin", "demo") is None
    assert "expected 8" in rollout.smoke_test("http://api", "8", "admin", "demo")


def test_api_logs_requests_and_predictions(tmp_path, monkeypatch):
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    joblib.dump(tiny_model(), model_dir / "pilot_model.joblib")
    (model_dir / "model_metadata.json").write_text(json.dumps({
        "mode": "pilot", "model_version": "pilot-log", "feature_columns": FEATURE_COLUMNS,
        "feature_version": FEATURE_VERSION, "classification_threshold": 0.5,
        "risk_medium_threshold": 0.3, "risk_high_threshold": 0.7}))
    log = tmp_path / "events.jsonl"
    monkeypatch.setattr(api, "MODEL_DIR", model_dir)
    monkeypatch.setenv("KKBOX_EVENT_LOG", str(log))
    monkeypatch.setenv("KKBOX_ALLOW_PILOT", "1")
    monkeypatch.setenv("KKBOX_API_KEY", "demo")
    api.load_model.cache_clear()
    client = TestClient(api.app)
    ok = client.post("/v1/predictions/manual", headers={"x-api-key": "demo"},
                     json={"features": {name: 1.0 for name in FEATURE_COLUMNS}})
    assert ok.status_code == 200
    assert client.post("/v1/predictions/manual", json={}).status_code == 401
    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert [event["event"] for event in events] == ["prediction", "request", "request"]
    assert events[0]["mode"] == "manual_scenario" and "features" not in events[0]
    assert (events[1]["status"], events[1]["model_version"]) == (200, "pilot-log")
    assert events[2]["status"] == 401 and events[1]["latency_ms"] >= 0
    api.load_model.cache_clear()


def replay(features, status=200, latency=10.0):
    return [{"event": "request", "status": status, "latency_ms": latency},
            {"event": "prediction", "mode": "historical_replay", "model_version": "3", "prediction": 1,
             "features": features}]


def test_monitor_flags_latency_errors_and_drift():
    rng = np.random.default_rng(0)
    reference = {name: rng.normal(0, 1, 5000) for name in FEATURE_COLUMNS}
    shifted = set(FEATURE_COLUMNS[:3])
    events = []
    for index in range(300):
        features = {name: float(rng.normal(3 if name in shifted else 0, 1)) for name in FEATURE_COLUMNS}
        events += replay(features, status=500 if index < 30 else 200, latency=2000 if index < 50 else 10)
    limits = {"max_p95_ms": 1000, "max_error_rate": 0.02, "min_drift_samples": 200, "drift_min_features": 3}
    report = monitor.summarize(events, reference, **limits)
    assert report["requests"] == 300 and report["error_rate"] == 0.1
    assert len(report["alerts"]) == 3  # latency, 5xx and drift
    assert set(report["drift"]["flagged_features"]) == shifted
    assert report["retrain_recommended"] is True
    assert report["predictions_by_model_version"] == {"3": 300}

    quiet = monitor.summarize(events[:200], reference, **limits)  # 100 replays: too few for PSI
    assert quiet["drift"] is None and quiet["retrain_recommended"] is False
    assert monitor.summarize([], reference, **limits)["alerts"] == []


def test_drift_alone_fails_the_monitor_job():
    """A healthy, fast API whose inputs drifted must still alert someone (the job fails, GitHub emails)."""
    rng = np.random.default_rng(1)
    reference = {name: rng.normal(0, 1, 5000) for name in FEATURE_COLUMNS}
    shifted = set(FEATURE_COLUMNS[:3])
    events = []
    for _ in range(300):
        events += replay({name: float(rng.normal(3 if name in shifted else 0, 1)) for name in FEATURE_COLUMNS},
                         status=200, latency=10)
    limits = {"max_p95_ms": 1000, "max_error_rate": 0.02, "min_drift_samples": 200, "drift_min_features": 3}
    report = monitor.summarize(events, reference, **limits)
    assert report["alerts"] == [f"drift on 3 features: {', '.join(FEATURE_COLUMNS[:3])}"]
    # Two drifted features stay below the threshold: logged in the report, no email.
    two = monitor.summarize(events, reference, **{**limits, "drift_min_features": 4})
    assert two["alerts"] == [] and two["retrain_recommended"] is False


def test_monitor_reference_is_the_serving_models_training_period(tmp_path):
    metadata = tmp_path / "model_metadata.json"
    assert monitor.reference_period_for(metadata) == "2017-02"  # no metadata yet: configured train period
    metadata.write_text(json.dumps({"train_period": "2016-12"}), encoding="utf-8")
    assert monitor.reference_period_for(metadata) == "2016-12"


def test_monitor_skips_torn_log_lines(tmp_path):
    log = tmp_path / "events.jsonl"
    log.write_text('{"ts": 100, "event": "request"}\n{"ts": 200, "ev\n{"ts": 300, "event": "request"}\n')
    assert [event["ts"] for event in monitor.read_events(log, since=150)] == [300]
    assert monitor.read_events(tmp_path / "missing.jsonl", since=0) == []
