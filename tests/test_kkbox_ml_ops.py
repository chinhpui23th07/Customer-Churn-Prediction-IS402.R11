"""Verification tests for KKBox ML pipeline, drift, Feast, figures, and Azure VM deploy contracts."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from feast import FeatureStore

from data.kkbox_feast.definitions import build_definitions
from scripts.download_kkbox import _verify_integrity, _verify_sha256, build_http_session
from scripts.kkbox_compare_models import selected_package_versions, tree_and_linear_models
from scripts.kkbox_latency_probe import probe as probe_latency
from scripts.kkbox_make_figures import figure_drift, figure_model, figure_pr_curve, validate
from scripts.kkbox_permutation_importance import sample_cohort
from src.kkbox.drift import compare_feature, population_stability_index
from src.kkbox.serving_store import classify_probability, normalize_thresholds
from src.kkbox.train import build_candidates, compute_risk_thresholds, metrics

ROOT = Path(__file__).resolve().parents[1]


def test_train_calibration_metrics_and_no_minus_one_imputation():
    candidates = build_candidates()
    assert set(candidates) == {"logistic_regression", "xgboost"}
    lr_steps = candidates["logistic_regression"].estimator.named_steps
    imputer = lr_steps["simpleimputer"]
    assert imputer.strategy == "median" and imputer.add_indicator is True
    # XGBoost receives native NaNs directly (not wrapped in SimpleImputer(fill_value=-1))
    assert not hasattr(candidates["xgboost"].estimator, "named_steps")

    y = np.array([0, 0, 0, 1, 1, 1])
    p = np.array([0.1, 0.2, 0.4, 0.6, 0.8, 0.9])
    res = metrics(y, p, 0.5)
    assert "brier_score" in res and 0.0 <= res["brier_score"] <= 1.0
    assert "ece" in res and 0.0 <= res["ece"] <= 1.0

    # LIVE-08 / ML-04 full monotonic risk threshold guarantee: 0 < med <= cls <= high (incl. NaN & 0.0)
    for probs, cls_thr in (
        (np.array([0.05, 0.1, 0.2, 0.3, 0.4]), 0.7),
        (np.array([0.35, 0.4, 0.5, 0.6, 0.8]), 0.25),
        (np.array([0.0, 0.0, 0.0, 0.1, 0.9]), 0.3),
        (np.array([0.5, 0.5, 0.5, 0.5, 0.5]), 0.5),
        (np.array([0.0, np.nan, 0.2, 0.4]), 0.0),
    ):
        clamped_cls = max(1e-6, min(1.0, cls_thr))
        med, high = compute_risk_thresholds(probs, classification_threshold=cls_thr)
        assert 0.0 < med <= clamped_cls <= high and med < high
        meta = normalize_thresholds({
            "classification_threshold": clamped_cls,
            "risk_medium_threshold": med,
            "risk_high_threshold": high,
        })
        for prob in np.linspace(0.0, 1.0, 101):
            pred, risk = classify_probability(float(prob), meta)
            assert not (pred == 0 and risk == "high")
            assert not (pred == 1 and risk == "low")


def test_drift_zero_mass_collapse_fix_and_empty_array_safety():
    # ML-06: 95% zeros in reference vs shifted current MUST detect high PSI (never 0.0)
    ref = np.r_[np.zeros(950), np.linspace(1.0, 100.0, 50)]
    cur_shifted = np.r_[np.zeros(400), np.linspace(1.0, 500.0, 600)]
    psi_same = population_stability_index(ref, ref.copy())
    psi_shift = population_stability_index(ref, cur_shifted)
    assert psi_same == pytest.approx(0.0, abs=1e-9)
    assert psi_shift is not None and psi_shift > 0.5

    detail = compare_feature(ref, cur_shifted)
    assert detail["drift_flag"] is True
    assert detail["normalized_wasserstein"] is not None and detail["normalized_wasserstein"] > 0.25

    # Empty arrays must not raise ZeroDivisionError
    empty = compare_feature(np.array([]), np.array([]))
    assert empty["psi"] is None and empty["reference_missing_rate"] == 1.0


def test_feast_relative_definitions_apply_and_lookup(tmp_path):
    (tmp_path / "feature_store.yaml").write_text(
        "project: kkbox_test\nregistry: data/registry.db\nprovider: local\n"
        "offline_store:\n  type: file\nonline_store:\n  type: sqlite\n  path: data/online_store.db\n",
        encoding="utf-8",
    )
    snap, src, fv = build_definitions()
    assert src.path == "churn_features.parquet"

    df = pd.DataFrame({
        "snapshot_key": ["100|2017-02-28"],
        "event_timestamp": [pd.Timestamp("2017-02-28 23:59:59", tz="UTC")],
        "txn_count_30d": [1], "paid_amount_30d": [149.0], "cancel_count_90d": [0],
        "days_since_last_txn": [5], "last_auto_renew": [1], "days_until_expiry": [25],
        "active_days_30d": [10], "listening_secs_30d": [1234.5], "days_since_last_listen": [1],
        "registration_tenure_days": [365], "has_txn_history": [1], "has_listening_history": [1],
    })
    df.to_parquet(tmp_path / "churn_features.parquet", index=False)
    store = FeatureStore(repo_path=str(tmp_path))
    store.apply([snap, src, fv])
    store.write_to_online_store("kkbox_churn_features", df)
    out = store.get_online_features(
        features=["kkbox_churn_features:txn_count_30d", "kkbox_churn_features:listening_secs_30d"],
        entity_rows=[{"snapshot_key": "100|2017-02-28"}],
    ).to_dict()
    assert out["txn_count_30d"] == [1]
    assert out["listening_secs_30d"] == [1234.5]


def test_figures_null_psi_xgboost_spelling_dynamic_height_and_overflow():
    model_report = {
        "mode": "full",
        "model": "xgboost",
        "model_version": "2",
        "source_revision_sha": "abc",
        "candidate_validation": {
            "xgboost": {"pr_auc": 0.61},
            "lightgbm": {"pr_auc": 0.60},
            "catboost": {"pr_auc": 0.59},
            "tabm_mini": {"pr_auc": 0.58},
            "logistic_regression": {"pr_auc": 0.45},
        },
        "test": {"pr_auc": 0.60, "roc_auc": 0.89, "positive_rate": 0.06, "confusion_matrix": [[100, 5], [10, 40]]},
        "test_pr_curve": {"recall": [0.0, 0.5, 1.0], "precision": [1.0, 0.7, 0.06]},
    }
    svg_model = figure_model(model_report, pilot=False)
    assert "XGBoost" in svg_model and "Xgboost" not in svg_model
    assert "viewBox=\"0 0 760 743\"" in svg_model

    svg_pr = figure_pr_curve(model_report, pilot=False)
    assert ">PRECISION<" in svg_pr
    assert "\u2013" not in svg_pr and "\u2014" not in svg_pr

    drift_report = {
        "mode": "full",
        "source_revision_sha": "abc",
        "flagged_features": ["paid_amount_30d"],
        "features": {
            "paid_amount_30d": {"psi": 0.85, "drift_flag": True},
            "days_since_last_listen": {"psi": None, "drift_flag": False},
        },
    }
    svg_drift = figure_drift(drift_report, pilot=False)
    assert "0.850 &gt;" in svg_drift
    assert ">N/A<" in svg_drift

    audit = {"status": "full_cohort", "complete_source": True, "input_file_count": 32,
             "input_bytes": 7_522_254_856, "source_revision_sha": "abc"}
    assert validate(audit, model_report, drift_report, allow_pilot=False) is False


def test_download_retry_session_and_sha256_verification(tmp_path):
    with build_http_session() as session:
        adapter = session.get_adapter("https://huggingface.co")
        assert adapter.max_retries.total == 5
    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"kkbox-data")
    good_sha = hashlib.sha256(b"kkbox-data").hexdigest()
    assert _verify_sha256(sample, good_sha) == good_sha
    assert _verify_integrity(sample, len(b"kkbox-data"), good_sha) == (good_sha, "sha256+bytes")
    assert _verify_integrity(sample, len(b"kkbox-data"), None) == (good_sha, "bytes_only")
    with pytest.raises(RuntimeError, match="Byte-size mismatch"):
        _verify_integrity(sample, len(b"kkbox-data") + 1, good_sha)
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        _verify_sha256(sample, "0" * 64)


def test_azure_vm_deploy_ci_dvc_and_requirements_contracts():
    deploy_sh = (ROOT / "deploy/kkbox/deploy_from_runner.sh").read_text(encoding="utf-8")
    assert "trap 'restore_old' ERR" in deploy_sh
    assert "sudo systemctl stop caddy" not in deploy_sh
    assert "/ready" in deploy_sh
    assert "sync_systemd_if_permitted" in deploy_sh and "sync_caddy_if_permitted" in deploy_sh
    assert "caddy validate --config" in deploy_sh and "sudo -n install" in deploy_sh
    assert 'stage_dir/api.py' in deploy_sh and "sudo -n systemctl restart kkbox-api" in deploy_sh

    caddy = (ROOT / "deploy/kkbox/Caddyfile").read_text(encoding="utf-8")
    assert "{$KKBOX_DOMAIN:" in caddy
    assert "max_size 512KB" in caddy
    assert "-Server" in caddy
    for hdr in ("Strict-Transport-Security", "Content-Security-Policy", "X-Frame-Options",
                "X-Content-Type-Options", "Referrer-Policy", "Permissions-Policy"):
        assert hdr in caddy

    service = (ROOT / "deploy/kkbox/kkbox-api.service").read_text(encoding="utf-8")
    assert "--workers 1" in service and "--workers 2" not in service
    assert "--no-server-header" in service and "--proxy-headers" in service
    assert "--forwarded-allow-ips=127.0.0.1" in service
    assert "NoNewPrivileges=true" in service and "MemoryMax=2G" in service
    assert "-/home/azureuser/churn/mlruns" in service

    install_sh = (ROOT / "deploy/kkbox/install_vm.sh").read_text(encoding="utf-8")
    assert "KKBOX_ADMIN_API_KEY" in install_sh and "systemctl restart kkbox-api" in install_sh
    assert "mkdir -p /home/azureuser/churn/data /home/azureuser/churn/mlruns" in install_sh

    smoke_yml = (ROOT / ".github/workflows/kkbox_smoke_deploy_runner.yml").read_text(encoding="utf-8")
    assert 'import httpx' in smoke_yml and 'httpx==0.28.1' in smoke_yml
    full_yml = (ROOT / ".github/workflows/kkbox_full_runner.yml").read_text(encoding="utf-8")
    assert "refs/heads/feat/kkbox-churn-pipeline-pilot" in full_yml
    assert "pytest tests/test_kkbox_*.py --ignore=tests/test_kkbox_features.py" in full_yml
    ci_yml = (ROOT / ".github/workflows/kkbox_ci.yml").read_text(encoding="utf-8")
    for rel_script in (
        ".dvc/config", ".github/workflows/kkbox_full_runner.yml",
        ".github/workflows/kkbox_smoke_deploy_runner.yml",
        "scripts/kkbox_compare_models.py", "scripts/kkbox_permutation_importance.py",
        "scripts/kkbox_benchmark_blob.py", "scripts/kkbox_benchmark_parquet.py",
        "scripts/inspect_kkbox_source.py", "scripts/kkbox_pick_demo_key.py",
        "scripts/run_kkbox_tests.ps1",
    ):
        assert rel_script in ci_yml
    app_js = (ROOT / "src/kkbox/web/app.js").read_text(encoding="utf-8")
    assert "fetch('/ready'" in app_js

    dvc_cfg = (ROOT / ".dvc/config").read_text(encoding="utf-8")
    assert "remote = azure_storage" in dvc_cfg
    import yaml
    feast_cfg = yaml.safe_load((ROOT / "data/kkbox_feast/feature_store.yaml").read_text(encoding="utf-8"))
    assert feast_cfg["registry"] == "data/registry.db" and feast_cfg["online_store"]["path"] == "data/online_store.db"

    reqs = (ROOT / "requirements-kkbox.txt").read_text(encoding="utf-8")
    reqs_az = (ROOT / "requirements-kkbox-azure.txt").read_text(encoding="utf-8")
    allowed_core = {
        "numpy", "pandas", "pyarrow", "duckdb", "pyspark", "scipy",
        "scikit-learn", "xgboost", "lightgbm", "catboost", "matplotlib",
        "threadpoolctl", "fastapi", "pydantic", "mlflow", "feast", "dvc",
        "uvicorn", "requests", "joblib", "pytest", "httpx",
    }
    parsed_core = {
        line.split("==", 1)[0].strip().lower()
        for line in reqs.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert parsed_core == allowed_core
    assert "azure-storage-blob==" in reqs_az
    assert "dvc[azure]==" in reqs_az


def test_helper_scripts_hardening_and_lazy_imports(monkeypatch):
    # compare_models: median+indicator for LR, native NaN for XGBoost, no torch/tabm required
    models = tree_and_linear_models(threads=1, selected=["logistic_regression", "xgboost"])
    assert set(models) == {"logistic_regression", "xgboost"}
    lr_imp = models["logistic_regression"].named_steps["simpleimputer"]
    assert lr_imp.strategy == "median" and lr_imp.add_indicator is True
    assert not hasattr(models["xgboost"], "named_steps")
    pkgs = selected_package_versions(["xgboost"])
    assert "xgboost" in pkgs and "torch" not in pkgs and "tabm" not in pkgs

    # permutation_importance: stratified sampling, tiny sample_size fallback & model metadata fallback
    frame = pd.DataFrame({"subscriber_key": np.arange(200), "is_churn": np.r_[np.zeros(160, dtype=int), np.ones(40, dtype=int)]})
    sampled = sample_cohort(frame, sample_size=50, seed=42)
    assert len(sampled) == 50 and sampled["is_churn"].mean() == pytest.approx(0.2, abs=0.01)
    assert len(sample_cohort(frame, sample_size=1, seed=42)) == 1
    perm_src = (ROOT / "scripts/kkbox_permutation_importance.py").read_text(encoding="utf-8")
    assert 'metadata.get("model", metadata.get("champion", "KKBoxChurn"))' in perm_src

    # latency_probe: http_429_count tracking and min_interval_ms pacing
    class _FakeResp:
        def __init__(self, status):
            self.status_code = status
        def raise_for_status(self):
            if self.status_code >= 400:
                import requests
                raise requests.HTTPError(f"HTTP {self.status_code}")
        def json(self):
            return {"churn_probability": 0.25, "prediction": 0, "model_version": "1", "feature_version": "kkbox-v1"}

    codes = iter([200, 429, 200])
    class _FakeSession:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, *a, **kw): return _FakeResp(next(codes))

    import scripts.kkbox_latency_probe as lp
    monkeypatch.setattr(lp.requests, "Session", _FakeSession)
    res = probe_latency("east", "https://example.test", {"subscriber_key": "1", "as_of_date": "2017-02-28"}, "k", 0, 3, 5.0, min_interval_ms=1.0)
    assert res["http_429_count"] == 1 and res["successful"] == 2 and res["errors"] == 1

    # benchmark_blob: ASCII hyphen + upload wrapped inside try/finally
    blob_src = (ROOT / "scripts/kkbox_benchmark_blob.py").read_text(encoding="utf-8")
    assert "\u2013" not in blob_src and "\u2014" not in blob_src
    assert blob_src.index("try:") < blob_src.index("blob.upload_blob(") < blob_src.index("finally:")

    # run_kkbox_tests.ps1 includes hardening & ml_ops and guards java.exe under -SkipSpark
    ps1 = (ROOT / "scripts/run_kkbox_tests.ps1").read_text(encoding="utf-8")
    assert "tests/test_kkbox_hardening.py" in ps1 and "tests/test_kkbox_ml_ops.py" in ps1
    assert ps1.index("if (-not $SkipSpark)") < ps1.index("Get-Command java.exe")
