"""Adversarial hardening tests for KKBox API security, validation, batching, and Web UI."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import joblib
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from src.kkbox import api
from src.kkbox.contract import ALLOWED_CUTOFFS, FEATURE_COLUMNS, FEATURE_VERSION
from src.kkbox.serving_store import classify_probability, normalize_thresholds, predict_probabilities_batch

ROOT = Path(__file__).resolve().parents[1]
VALID_KEY = "18446744073709551614"
VALID_FEATURES = {
    "txn_count_30d": 1, "paid_amount_30d": 149.0, "cancel_count_90d": 0,
    "days_since_last_txn": 10.0, "last_auto_renew": 1, "days_until_expiry": 20.0,
    "active_days_30d": 12, "listening_secs_30d": 36000.0, "days_since_last_listen": 2.0,
    "registration_tenure_days": 400.0, "has_txn_history": 1, "has_listening_history": 1,
}
NO_TXN_BASE = {
    **VALID_FEATURES, "has_txn_history": 0, "txn_count_30d": 0, "paid_amount_30d": 0.0,
    "cancel_count_90d": 0, "last_auto_renew": None, "days_since_last_txn": None, "days_until_expiry": None,
}
NO_LISTEN_BASE = {
    **VALID_FEATURES, "has_listening_history": 0, "active_days_30d": 0,
    "listening_secs_30d": 0.0, "days_since_last_listen": None,
}


@pytest.fixture()
def configured_client(tmp_path, monkeypatch):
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
        "mode": "pilot", "model_version": "pilot-hardening",
        "feature_columns": FEATURE_COLUMNS, "feature_version": FEATURE_VERSION,
        "classification_threshold": 0.7, "risk_medium_threshold": 0.4, "risk_high_threshold": 0.3,
    }), encoding="utf-8")

    table = pa.table({
        "snapshot_key": [f"{VALID_KEY}|2017-02-28", "42|2017-01-31"],
        **{name: [1.0, 0.0] for name in FEATURE_COLUMNS},
    })
    feature_file = tmp_path / "features.parquet"
    pq.write_table(table, feature_file)

    for k, v in {
        "KKBOX_MODEL_DIR": str(model_dir), "KKBOX_FEATURE_PATH": str(feature_file),
        "KKBOX_ALLOW_PILOT": "1", "KKBOX_FEATURE_BACKEND": "parquet",
        "KKBOX_API_KEY": "demo-secret-key", "KKBOX_ADMIN_API_KEY": "admin-secret-key",
        "KKBOX_RATE_LIMIT_PER_MIN": "60",
    }.items():
        monkeypatch.setenv(k, v)
    api.load_model.cache_clear()
    api.feast_store.cache_clear()
    api.reset_rate_limiter()
    yield TestClient(api.app), model_dir
    api.load_model.cache_clear()
    api.feast_store.cache_clear()
    api.reset_rate_limiter()


def test_pre_body_auth_content_type_body_caps_and_no_reflection(configured_client):
    client, _ = configured_client
    auth = {"X-API-Key": "demo-secret-key"}

    # LIVE-06: wrong/missing key + invalid body MUST return 401 (never 422 schema leak)
    r_no_key = client.post("/v1/predictions", json={"bad": 1})
    assert r_no_key.status_code == 401
    r_bad_key = client.post("/v1/predictions", headers={"X-API-Key": "wrong"}, json={"bad": 1})
    assert r_bad_key.status_code == 401

    # LIVE-20: non-JSON Content-Type -> 415
    r_ct = client.post("/v1/predictions", headers={**auth, "Content-Type": "text/plain"}, content="hello")
    assert r_ct.status_code == 415

    # LIVE-02: body size cap 256 KiB single, 512 KiB batch -> 413
    big_single = '{"subscriber_key":"' + ("1" * (260 * 1024)) + '","as_of_date":"2017-02-28"}'
    r_413_single = client.post("/v1/predictions", headers={**auth, "Content-Type": "application/json"}, content=big_single)
    assert r_413_single.status_code == 413
    big_batch = '{"items":[' + ",".join(['{"subscriber_key":"1","as_of_date":"2017-02-28"}'] * 12000) + "]}"
    assert len(big_batch) > 512 * 1024
    r_413_batch = client.post("/v1/predictions/batch", headers={**auth, "Content-Type": "application/json"}, content=big_batch)
    assert r_413_batch.status_code == 413

    # LIVE-02: 5000-digit subscriber_key -> 422 without int_max_str_digits error or payload echo
    huge_key = "9" * 5000
    r_digits = client.post("/v1/predictions", headers=auth, json={"subscriber_key": huge_key, "as_of_date": "2017-02-28"})
    assert r_digits.status_code == 422
    assert "int_max_str_digits" not in r_digits.text
    assert "99999999999999999999999" not in r_digits.text
    assert len(r_digits.text) < 512

    # LIVE-02: 101-row batch -> compact 422 without echoing items
    items_101 = [{"subscriber_key": str(i + 1), "as_of_date": "2017-02-28"} for i in range(101)]
    r_101 = client.post("/v1/predictions/batch", headers=auth, json={"items": items_101})
    assert r_101.status_code == 422
    assert len(r_101.text) < 512


@pytest.mark.parametrize("base,overrides", [
    (VALID_FEATURES, {"paid_amount_30d": 3.4e38}),
    (VALID_FEATURES, {"paid_amount_30d": 1_000_000_001.0}),
    (VALID_FEATURES, {"txn_count_30d": 1_000_001}),
    (VALID_FEATURES, {"cancel_count_90d": 1_000_001}),
    (VALID_FEATURES, {"paid_amount_30d": -1e39}),
    (VALID_FEATURES, {"paid_amount_30d": 1e308}),
    (VALID_FEATURES, {"txn_count_30d": True}),
    (VALID_FEATURES, {"txn_count_30d": False}),
    (VALID_FEATURES, {"txn_count_30d": "1"}),
    (VALID_FEATURES, {"paid_amount_30d": -5.0}),
    (VALID_FEATURES, {"listening_secs_30d": -1.0}),
    (VALID_FEATURES, {"days_until_expiry": -40000}),
    (VALID_FEATURES, {"days_until_expiry": 40000}),
    (VALID_FEATURES, {"txn_count_30d": 1.5}),
    (VALID_FEATURES, {"cancel_count_90d": 0.5}),
    (VALID_FEATURES, {"active_days_30d": 2.5}),
    (VALID_FEATURES, {"last_auto_renew": 99}),
    (VALID_FEATURES, {"has_txn_history": 5}),
    (VALID_FEATURES, {"has_listening_history": 7}),
    (VALID_FEATURES, {"active_days_30d": 31}),
    (VALID_FEATURES, {"listening_secs_30d": 2_592_001}),
    (VALID_FEATURES, {"days_since_last_txn": 36501}),
    (VALID_FEATURES, {"days_since_last_listen": 36501}),
    (VALID_FEATURES, {"registration_tenure_days": 36501}),
    # All 13+ ETL-grounded cross-field contradictions tested in isolation
    (NO_TXN_BASE, {"txn_count_30d": 1}),
    (NO_TXN_BASE, {"paid_amount_30d": 10.0}),
    (NO_TXN_BASE, {"cancel_count_90d": 1}),
    (NO_TXN_BASE, {"last_auto_renew": 1}),
    (NO_TXN_BASE, {"days_since_last_txn": 5.0}),
    (NO_TXN_BASE, {"days_until_expiry": 10.0}),
    (NO_LISTEN_BASE, {"active_days_30d": 1}),
    (NO_LISTEN_BASE, {"listening_secs_30d": 10.0}),
    (NO_LISTEN_BASE, {"days_since_last_listen": 5.0}),
    (VALID_FEATURES, {"active_days_30d": 0, "listening_secs_30d": 60.0}),
    (VALID_FEATURES, {"active_days_30d": 3, "listening_secs_30d": 0.0}),
    (VALID_FEATURES, {"active_days_30d": 2, "listening_secs_30d": 172_801.0}),
    (VALID_FEATURES, {"active_days_30d": 10, "listening_secs_30d": 3600.0, "days_since_last_listen": 21.0}),
    (VALID_FEATURES, {"active_days_30d": 1, "listening_secs_30d": 60.0, "days_since_last_listen": 30.0}),
    (VALID_FEATURES, {"active_days_30d": 0, "listening_secs_30d": 0.0, "days_since_last_listen": 29.0}),
    (VALID_FEATURES, {"txn_count_30d": 1, "days_since_last_txn": 30.0}),
    (VALID_FEATURES, {"txn_count_30d": 0, "paid_amount_30d": 0.0, "days_since_last_txn": 29.0}),
    (VALID_FEATURES, {"txn_count_30d": 0, "paid_amount_30d": 50.0}),
    (VALID_FEATURES, {"registration_tenure_days": 30, "days_since_last_listen": 40, "active_days_30d": 0, "listening_secs_30d": 0.0}),
    (VALID_FEATURES, {"registration_tenure_days": 30, "days_since_last_txn": 45, "txn_count_30d": 0, "paid_amount_30d": 0.0}),
    (VALID_FEATURES, {"registration_tenure_days": 5, "active_days_30d": 7, "listening_secs_30d": 700.0, "days_since_last_listen": 0.0, "days_since_last_txn": 2.0}),
])
def test_strict_manual_feature_validation(configured_client, base, overrides):
    client, _ = configured_client
    payload = {**base, **overrides}
    resp = client.post("/v1/predictions/manual", headers={"X-API-Key": "demo-secret-key"}, json={"features": payload})
    assert resp.status_code == 422, f"Expected 422 for {overrides}, got {resp.status_code}: {resp.text}"


def test_manual_valid_boundaries_and_monotonic_risk(configured_client):
    client, _ = configured_client
    hdr = {"X-API-Key": "demo-secret-key"}
    for valid_payload in (
        {**VALID_FEATURES, "days_until_expiry": -15, "paid_amount_30d": 1_000_000_000.0},
        NO_TXN_BASE, NO_LISTEN_BASE,
        {**VALID_FEATURES, "active_days_30d": 10, "listening_secs_30d": 864_000.0,
         "days_since_last_listen": 20.0, "txn_count_30d": 1, "days_since_last_txn": 29.0,
         "registration_tenure_days": 29.0},
        {**VALID_FEATURES, "registration_tenure_days": 0.0, "active_days_30d": 1,
         "listening_secs_30d": 100.0, "days_since_last_listen": 0.0, "days_since_last_txn": 0.0},
    ):
        resp = client.post("/v1/predictions/manual", headers=hdr, json={"features": valid_payload})
        assert resp.status_code == 200, f"Unexpected {resp.status_code}: {resp.text}"
        body = resp.json()
        assert not (body["prediction"] == 0 and body["risk_level"] == "high")
        assert not (body["prediction"] == 1 and body["risk_level"] == "low")
    # Dynamic ALLOWED_CUTOFFS & NaN threshold normalization checks
    assert api.PredictionRequest.model_validate({"subscriber_key": VALID_KEY, "as_of_date": sorted(ALLOWED_CUTOFFS)[0]})
    norm = normalize_thresholds({"classification_threshold": 0.25, "risk_medium_threshold": 0.4, "risk_high_threshold": 0.7})
    assert 0 < norm["risk_medium_threshold"] <= norm["classification_threshold"] <= norm["risk_high_threshold"]
    assert classify_probability(0.30, norm) == (1, "medium")
    nan_norm = normalize_thresholds({"classification_threshold": 0.5, "risk_medium_threshold": float("nan"), "risk_high_threshold": float("nan")})
    assert 0 < nan_norm["risk_medium_threshold"] <= nan_norm["classification_threshold"] <= nan_norm["risk_high_threshold"]
    assert classify_probability(0.60, nan_norm) == (1, "high")


def test_admin_reload_atomic_preservation_headers_cors_docs_rate_limit(configured_client, monkeypatch):
    client, model_dir = configured_client
    demo_headers = {"X-API-Key": "demo-secret-key"}
    admin_headers = {"X-API-Key": "admin-secret-key"}

    # LIVE-07: demo key rejected on reload (with or without trailing slash), admin key succeeds
    assert client.post("/v1/model/reload", headers=demo_headers).status_code == 401
    assert client.post("/v1/model/reload/", headers=demo_headers, follow_redirects=False).status_code == 401
    assert client.post("/v1/model/reload", headers=admin_headers).status_code == 200

    # LIVE-07: atomic safe reload preserves previous model if reload fails
    (model_dir / "model_metadata.json").write_text("{corrupt", encoding="utf-8")
    assert client.post("/v1/model/reload", headers=admin_headers).status_code == 503
    still_ok = client.post("/v1/predictions", headers=demo_headers, json={"subscriber_key": VALID_KEY, "as_of_date": "2017-02-28"})
    assert still_ok.status_code == 200

    # LIVE-09: OWASP 6/6 headers + Cache-Control: no-store + masked Server + CORS OPTIONS
    for header in (
        "strict-transport-security", "content-security-policy", "x-frame-options",
        "x-content-type-options", "referrer-policy", "permissions-policy",
    ):
        assert header in still_ok.headers
    assert still_ok.headers["x-frame-options"] == "DENY"
    assert still_ok.headers["x-content-type-options"] == "nosniff"
    assert still_ok.headers["server"] == "kkbox-api"
    assert still_ok.headers["cache-control"] == "no-store"

    preflight = client.options("/v1/predictions", headers={"Origin": "http://localhost:8000", "Access-Control-Request-Method": "POST"})
    assert preflight.status_code == 200 and preflight.headers.get("access-control-allow-origin") == "http://localhost:8000"
    assert preflight.headers.get("x-frame-options") == "DENY"

    # Early guard rejections (401/415) MUST still carry CORS and OWASP headers
    cors_401 = client.post("/v1/predictions", headers={"Origin": "http://localhost:8000", "X-API-Key": "wrong"}, json={"bad": 1})
    assert cors_401.status_code == 401 and cors_401.headers.get("access-control-allow-origin") == "http://localhost:8000"
    assert cors_401.headers.get("x-frame-options") == "DENY"

    # Negative Content-Length rejected cleanly with 400
    assert client.post("/v1/predictions", headers={**demo_headers, "Content-Type": "application/json", "Content-Length": "-5"}, content="{}").status_code == 400

    # LIVE-16: OpenAPI security scheme + ReDoc CSP + DISABLE_API_DOCS=1 gate
    schema = client.get("/openapi.json")
    assert schema.status_code == 200 and "APIKeyHeader" in schema.json()["components"]["securitySchemes"]
    redoc = client.get("/redoc")
    assert redoc.status_code == 200
    csp = redoc.headers["content-security-policy"]
    assert "worker-src 'self' blob:" in csp and "https://fonts.googleapis.com" in csp and "https://cdn.redoc.ly" in csp
    monkeypatch.setenv("DISABLE_API_DOCS", "1")
    for doc_path in ("/docs", "/docs/", "/redoc", "/redoc/", "/openapi.json", "/openapi.json/"):
        r_doc = client.get(doc_path, follow_redirects=False)
        assert r_doc.status_code == 404 and "'unsafe-inline'" not in r_doc.headers["content-security-policy"]
    monkeypatch.delenv("DISABLE_API_DOCS")

    # LIVE-10: Sliding window rate limiter -> 429 + Retry-After (and XFF spoof cannot bypass)
    monkeypatch.setenv("KKBOX_RATE_LIMIT_PER_MIN", "3")
    api.reset_rate_limiter()
    statuses = [
        client.post("/v1/predictions", headers={**demo_headers, "X-Forwarded-For": f"10.0.0.{idx}"},
                    json={"subscriber_key": VALID_KEY, "as_of_date": "2017-02-28"}).status_code
        for idx in range(4)
    ]
    assert statuses == [200, 200, 200, 429]
    r_429 = client.post("/v1/predictions", headers={**demo_headers, "Origin": "http://localhost:8000"},
                        json={"subscriber_key": VALID_KEY, "as_of_date": "2017-02-28"})
    assert r_429.status_code == 429 and int(r_429.headers["retry-after"]) >= 1
    assert r_429.headers.get("access-control-allow-origin") == "http://localhost:8000"


def test_routes_fail_closed_health_ready_and_vectorized_batch(configured_client, monkeypatch):
    client, _ = configured_client
    demo_headers = {"X-API-Key": "demo-secret-key"}
    assert client.get("/", follow_redirects=False).status_code == 307
    for route in ("/favicon.ico", "/health", "/v1/health", "/ready", "/v1/ready"):
        assert client.get(route).status_code == 200

    # LIVE-19: vectorized batch calls predict_proba once for multiple valid items
    model, _ = api.load_model()
    calls = []
    orig = model.predict_proba
    def spy(x):
        calls.append(x.shape)
        return orig(x)
    monkeypatch.setattr(model, "predict_proba", spy)
    resp = client.post("/v1/predictions/batch", headers=demo_headers, json={"items": [
        {"subscriber_key": VALID_KEY, "as_of_date": "2017-02-28"},
        {"subscriber_key": "42", "as_of_date": "2017-01-31"},
        {"subscriber_key": "999", "as_of_date": "2017-02-28"},
    ]})
    assert resp.status_code == 200
    assert resp.json()["succeeded"] == 2 and resp.json()["failed"] == 1
    assert len(calls) == 1 and calls[0] == (2, 12)

    # LIVE-19: all-None row in predict_probabilities_batch returns None even with SimpleImputer
    imp_model = make_pipeline(SimpleImputer(strategy="median"), LogisticRegression()).fit(
        np.vstack([np.zeros(12), np.ones(12)]).astype(np.float32), np.array([0, 1])
    )
    batch_probs = predict_probabilities_batch(imp_model, [[None] * 12, [1.0] * 12])
    assert batch_probs[0] is None and batch_probs[1] is not None

    # Dynamic KKBOX_MODEL_DIR switches model without manual cache_clear()
    alt_dir = (ROOT / "nonexistent_models_dir")
    monkeypatch.setenv("KKBOX_MODEL_DIR", str(alt_dir))
    assert client.get("/health").status_code == 503
    assert client.get("/v1/health").status_code == 503
    assert client.get("/ready").status_code == 503
    assert client.get("/v1/ready").status_code == 503


def test_ready_rejects_missing_feast_dbs_and_empty_parquet_dir(configured_client, tmp_path, monkeypatch):
    client, _ = configured_client
    # (a) Feast dir with only feature_store.yaml (missing registry.db & online_store.db) -> 503
    feast_dir = tmp_path / "feast_incomplete"
    feast_dir.mkdir()
    (feast_dir / "feature_store.yaml").write_text(
        "project: test\nregistry: data/registry.db\nprovider: local\n"
        "online_store:\n  type: sqlite\n  path: data/online_store.db\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("KKBOX_FEATURE_BACKEND", "feast")
    monkeypatch.setenv("KKBOX_FEAST_REPO", str(feast_dir))
    assert client.get("/ready").status_code == 503
    assert client.get("/v1/ready").status_code == 503
    # 0-byte or corrupt Feast DBs still -> 503; valid SQLite + valid protobuf registry -> 200
    (feast_dir / "data").mkdir()
    (feast_dir / "data" / "registry.db").write_bytes(b"")
    (feast_dir / "data" / "online_store.db").write_bytes(b"")
    assert client.get("/ready").status_code == 503
    (feast_dir / "data" / "registry.db").write_bytes(b"\n\x05feast")
    (feast_dir / "data" / "online_store.db").write_bytes(b"not-sqlite-header")
    assert client.get("/ready").status_code == 503
    (feast_dir / "data" / "online_store.db").unlink()
    conn = sqlite3.connect(feast_dir / "data" / "online_store.db")
    conn.execute("CREATE TABLE t (k TEXT)")
    conn.close()
    assert client.get("/ready").status_code == 503 and client.get("/v1/ready").status_code == 503
    from feast.protos.feast.core.Registry_pb2 import Registry as RegistryProto
    (feast_dir / "data" / "registry.db").write_bytes(RegistryProto(registry_schema_version="1").SerializeToString())
    assert client.get("/ready").status_code == 200 and client.get("/v1/ready").status_code == 200
    (feast_dir / "feature_store.yaml").write_text(":::[bad_yaml", encoding="utf-8")
    assert client.get("/ready").status_code == 503
    # (b) Empty or corrupt Parquet directory / glob -> 503; unknown backend -> 503 everywhere
    empty_pq = tmp_path / "empty_features"
    empty_pq.mkdir()
    monkeypatch.setenv("KKBOX_FEATURE_BACKEND", "parquet")
    monkeypatch.setenv("KKBOX_FEATURE_PATH", str(empty_pq / "**" / "*.parquet"))
    assert client.get("/ready").status_code == 503 and client.get("/v1/ready").status_code == 503
    (empty_pq / "corrupt.parquet").write_bytes(b"not-parquet")
    assert client.get("/ready").status_code == 503
    monkeypatch.setenv("KKBOX_FEATURE_BACKEND", "unsupported_backend")
    assert client.get("/ready").status_code == 503
    assert client.post("/v1/predictions", headers={"X-API-Key": "demo-secret-key"},
                       json={"subscriber_key": VALID_KEY, "as_of_date": "2017-02-28"}).status_code == 503


def test_web_ui_rfc4180_csv_parser_via_node():
    if shutil.which("node") is None:
        pytest.skip("node binary not installed on this runner")
    node_script = r"""
const assert = require('assert');
const {parseBatchCsv, validAsciiKey} = require('./src/kkbox/web/validators.js');
const bomQuoted = '\uFEFF"subscriber_key","as_of_date"\r\n\r\n" 100003 ","2017-02-28"\r\n18446744073709551614, 2017-01-31\r\n';
const rows = parseBatchCsv(bomQuoted);
assert.strictEqual(rows.length, 2);
assert.strictEqual(rows[0].subscriber_key, '100003');
assert.strictEqual(rows[1].as_of_date, '2017-01-31');
const spacedHeader = 'subscriber_key, as_of_date\n42,2017-02-28\n';
assert.strictEqual(parseBatchCsv(spacedHeader)[0].subscriber_key, '42');
assert.strictEqual(parseBatchCsv('subscriber_key;as_of_date\n42;2017-02-28')[0].subscriber_key, '42');
assert.strictEqual(parseBatchCsv('subscriber_key,as_of_date,\n42,2017-02-28,\n')[0].subscriber_key, '42');
assert.strictEqual(parseBatchCsv('subscriber_key;as_of_date;\n42;2017-02-28;\n')[0].as_of_date, '2017-02-28');
assert.throws(() => parseBatchCsv('subscriber_key;as_of_date\n42,2017-02-28'));
assert.throws(() => parseBatchCsv('subscriber_key,as_of_date\n42,2017-02-28,extra'));
assert.throws(() => parseBatchCsv('subscriber_key,as_of_date,,\n42,2017-02-28,,'));
assert.throws(() => parseBatchCsv('subscriber_key,as_of_date\n"42,2017-02-28'));
assert.strictEqual(validAsciiKey('abc-123'), true);
assert.strictEqual(validAsciiKey('abc 123'), false);
assert.strictEqual(validAsciiKey('khóa-việt'), false);
console.log('NODE_CSV_OK');
"""
    proc = subprocess.run(["node", "-e", node_script], cwd=ROOT, capture_output=True, text=True, check=True)
    assert "NODE_CSV_OK" in proc.stdout


def test_web_ui_hygiene_and_accessibility_contracts():
    web_dir = ROOT / "src" / "kkbox" / "web"
    for fname in ("index.html", "style.css", "validators.js", "app.js"):
        content = (web_dir / fname).read_text(encoding="utf-8")
        assert ("#" + "546afa") not in content.lower(), f"Disallowed accent color in {fname}"
    validators_js = (web_dir / "validators.js").read_text(encoding="utf-8")
    assert len(validators_js.splitlines()) < 200, "validators.js exceeds 200 lines"
    assert "\u2014" not in validators_js and "\u2013" not in validators_js, "Unicode dash in validators.js"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    css = (web_dir / "style.css").read_text(encoding="utf-8")
    assert '/demo/assets/validators.js' in html
    assert 'aria-controls="manual-form"' in html and 'role="tabpanel"' in html and 'aria-live="polite"' in html
    assert "position: sticky" in css and "font-size: 0" not in css
    assert 'input[type="file"]::file-selector-button' in css and "Inter," not in css
