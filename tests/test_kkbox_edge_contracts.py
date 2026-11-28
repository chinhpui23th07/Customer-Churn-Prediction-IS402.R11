"""Regression tests for Feast protobuf registry readiness and ETL-parity schema edge cases."""

from __future__ import annotations

import json
import sqlite3

import joblib
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from feast import FeatureStore
from feast.protos.feast.core.Registry_pb2 import Registry as RegistryProto
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from data.kkbox_feast.definitions import build_definitions
from src.kkbox import api
from src.kkbox.contract import FEATURE_COLUMNS, FEATURE_VERSION
from src.kkbox.serving_store import _is_valid_feast_file_registry

VALID_FEATURES = {
    "txn_count_30d": 1, "paid_amount_30d": 149.0, "cancel_count_90d": 0,
    "days_since_last_txn": 10.0, "last_auto_renew": 1, "days_until_expiry": 20.0,
    "active_days_30d": 12, "listening_secs_30d": 36000.0, "days_since_last_listen": 2.0,
    "registration_tenure_days": 400.0, "has_txn_history": 1, "has_listening_history": 1,
}
NO_TXN_BASE = {
    **VALID_FEATURES, "has_txn_history": 0, "txn_count_30d": 0, "paid_amount_30d": 0.0,
    "cancel_count_90d": 0, "last_auto_renew": None, "days_since_last_txn": None,
    "days_until_expiry": None,
}


@pytest.fixture()
def edge_client(tmp_path, monkeypatch):
    sample = np.vstack([np.zeros(len(FEATURE_COLUMNS)), np.ones(len(FEATURE_COLUMNS))]).astype(np.float32)
    model = make_pipeline(
        SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
        StandardScaler(),
        LogisticRegression(),
    ).fit(sample, np.array([0, 1]))
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    joblib.dump(model, model_dir / "pilot_model.joblib")
    (model_dir / "model_metadata.json").write_text(json.dumps({
        "mode": "pilot", "model_version": "pilot-edge",
        "feature_columns": FEATURE_COLUMNS, "feature_version": FEATURE_VERSION,
        "classification_threshold": 0.5, "risk_medium_threshold": 0.3, "risk_high_threshold": 0.7,
    }), encoding="utf-8")

    table = pa.table({
        "snapshot_key": ["42|2017-02-28"],
        **{name: [1.0] for name in FEATURE_COLUMNS},
    })
    feature_file = tmp_path / "features.parquet"
    pq.write_table(table, feature_file)

    for key, val in {
        "KKBOX_MODEL_DIR": str(model_dir),
        "KKBOX_FEATURE_PATH": str(feature_file),
        "KKBOX_ALLOW_PILOT": "1",
        "KKBOX_FEATURE_BACKEND": "parquet",
        "KKBOX_API_KEY": "edge-secret-key",
        "KKBOX_ADMIN_API_KEY": "edge-admin-key",
        "KKBOX_RATE_LIMIT_PER_MIN": "120",
    }.items():
        monkeypatch.setenv(key, val)
    api.load_model.cache_clear()
    api.feast_store.cache_clear()
    api.reset_rate_limiter()
    yield TestClient(api.app)
    api.load_model.cache_clear()
    api.feast_store.cache_clear()
    api.reset_rate_limiter()


def _create_sqlite_db(path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (k TEXT)")
    conn.close()


@pytest.mark.parametrize("corrupt_bytes", [
    b"CORRUPT_PROTOBUF_HEADER_BYTES" * 4,
    b"\n\x05feast",
    b"\x08\x01",
    b"\x00" * 32,
    b"SQLite format 3\x00" + b"\x00" * 100,
])
def test_ready_rejects_corrupt_feast_file_registry_protobuf(edge_client, tmp_path, monkeypatch, corrupt_bytes):
    feast_dir = tmp_path / "feast_corrupt"
    (feast_dir / "data").mkdir(parents=True)
    (feast_dir / "feature_store.yaml").write_text(
        "project: kkbox_churn\nregistry: data/registry.db\nprovider: local\n"
        "online_store:\n  type: sqlite\n  path: data/online_store.db\n",
        encoding="utf-8",
    )
    reg_path = feast_dir / "data" / "registry.db"
    reg_path.write_bytes(corrupt_bytes)
    _create_sqlite_db(feast_dir / "data" / "online_store.db")

    monkeypatch.setenv("KKBOX_FEATURE_BACKEND", "feast")
    monkeypatch.setenv("KKBOX_FEAST_REPO", str(feast_dir))
    assert _is_valid_feast_file_registry(reg_path) is False
    assert edge_client.get("/ready").status_code == 503
    assert edge_client.get("/v1/ready").status_code == 503


def test_ready_accepts_serialized_and_real_feast_apply_registry(edge_client, tmp_path, monkeypatch):
    # (1) Serialized RegistryProto with valid schema version
    feast_proto = tmp_path / "feast_proto"
    (feast_proto / "data").mkdir(parents=True)
    (feast_proto / "feature_store.yaml").write_text(
        "project: kkbox_churn\nregistry: data/registry.db\nprovider: local\n"
        "online_store:\n  type: sqlite\n  path: data/online_store.db\n",
        encoding="utf-8",
    )
    proto_reg = feast_proto / "data" / "registry.db"
    proto_reg.write_bytes(
        RegistryProto(registry_schema_version="1", version_id="kkbox-edge-test").SerializeToString()
    )
    _create_sqlite_db(feast_proto / "data" / "online_store.db")

    monkeypatch.setenv("KKBOX_FEATURE_BACKEND", "feast")
    monkeypatch.setenv("KKBOX_FEAST_REPO", str(feast_proto))
    assert _is_valid_feast_file_registry(proto_reg) is True
    assert edge_client.get("/ready").status_code == 200
    assert edge_client.get("/v1/ready").status_code == 200

    # (2) Real feast apply() registry.db + online_store.db
    feast_real = tmp_path / "feast_real"
    feast_real.mkdir()
    (feast_real / "feature_store.yaml").write_text(
        "project: kkbox_churn\nregistry: data/registry.db\nprovider: local\n"
        "offline_store:\n  type: file\nonline_store:\n  type: sqlite\n  path: data/online_store.db\n",
        encoding="utf-8",
    )
    snap, src, fv = build_definitions()
    df = pd.DataFrame({
        "snapshot_key": ["100|2017-02-28"],
        "event_timestamp": [pd.Timestamp("2017-02-28 23:59:59", tz="UTC")],
        "txn_count_30d": [1], "paid_amount_30d": [149.0], "cancel_count_90d": [0],
        "days_since_last_txn": [5], "last_auto_renew": [1], "days_until_expiry": [25],
        "active_days_30d": [10], "listening_secs_30d": [1234.5], "days_since_last_listen": [1],
        "registration_tenure_days": [365], "has_txn_history": [1], "has_listening_history": [1],
    })
    df.to_parquet(feast_real / "churn_features.parquet", index=False)
    store = FeatureStore(repo_path=str(feast_real))
    store.apply([snap, src, fv])
    store.write_to_online_store("kkbox_churn_features", df)

    real_reg = feast_real / "data" / "registry.db"
    monkeypatch.setenv("KKBOX_FEAST_REPO", str(feast_real))
    assert _is_valid_feast_file_registry(real_reg) is True
    assert edge_client.get("/ready").status_code == 200
    assert edge_client.get("/v1/ready").status_code == 200


@pytest.mark.parametrize("base,overrides", [
    # (2a) Float (29.0, 30.0) window gap for active_days_30d=0 and txn_count_30d=0
    (VALID_FEATURES, {"active_days_30d": 0, "listening_secs_30d": 0.0, "days_since_last_listen": 29.5}),
    (VALID_FEATURES, {"active_days_30d": 0, "listening_secs_30d": 0.0, "days_since_last_listen": 29.999}),
    (VALID_FEATURES, {"txn_count_30d": 0, "paid_amount_30d": 0.0, "days_since_last_txn": 29.5}),
    (VALID_FEATURES, {"txn_count_30d": 0, "paid_amount_30d": 0.0, "days_since_last_txn": 29.999}),
    # (2b) has_txn_history=0 rejects ANY non-null last_auto_renew (0 or 1)
    (NO_TXN_BASE, {"last_auto_renew": 0}),
    (NO_TXN_BASE, {"last_auto_renew": 1}),
    # (2c) cancel_count_90d > 0 rejects days_since_last_txn > 89.0
    (VALID_FEATURES, {"txn_count_30d": 0, "paid_amount_30d": 0.0, "cancel_count_90d": 1, "days_since_last_txn": 89.5}),
    (VALID_FEATURES, {"txn_count_30d": 0, "paid_amount_30d": 0.0, "cancel_count_90d": 1, "days_since_last_txn": 90.0}),
    (VALID_FEATURES, {"txn_count_30d": 0, "paid_amount_30d": 0.0, "cancel_count_90d": 2, "days_since_last_txn": 120.0}),
])
def test_schema_edge_contradictions_return_422(edge_client, base, overrides):
    resp = edge_client.post(
        "/v1/predictions/manual",
        headers={"X-API-Key": "edge-secret-key"},
        json={"features": {**base, **overrides}},
    )
    assert resp.status_code == 422, f"Expected 422 for {overrides}, got {resp.status_code}: {resp.text}"


@pytest.mark.parametrize("payload", [
    # (2a) Exact 30.0 boundary passes 200
    {**VALID_FEATURES, "active_days_30d": 0, "listening_secs_30d": 0.0, "days_since_last_listen": 30.0},
    {**VALID_FEATURES, "txn_count_30d": 0, "paid_amount_30d": 0.0, "days_since_last_txn": 30.0},
    # (2b) has_txn_history=0 with last_auto_renew=None passes 200
    NO_TXN_BASE,
    # (2c) cancel_count_90d=1 with days_since_last_txn=89.0 passes 200; cancel_count_90d=0 with 120.0 passes 200
    {**VALID_FEATURES, "txn_count_30d": 0, "paid_amount_30d": 0.0, "cancel_count_90d": 1, "days_since_last_txn": 89.0},
    {**VALID_FEATURES, "txn_count_30d": 0, "paid_amount_30d": 0.0, "cancel_count_90d": 0, "days_since_last_txn": 120.0},
])
def test_schema_edge_valid_boundaries_return_200(edge_client, payload):
    resp = edge_client.post(
        "/v1/predictions/manual",
        headers={"X-API-Key": "edge-secret-key"},
        json={"features": payload},
    )
    assert resp.status_code == 200, f"Expected 200 for boundary payload, got {resp.status_code}: {resp.text}"
