"""Historical KKBox churn API using the same feature columns as training."""

from __future__ import annotations

import hmac
import json
import math
import os
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Literal

import duckdb
import joblib
import numpy as np
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Security
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictFloat, field_validator, model_validator

from src.kkbox.contract import ALLOWED_CUTOFFS, FEATURE_COLUMNS, FEATURE_VERSION

MODEL_DIR = Path(os.getenv("KKBOX_MODEL_DIR", "data/kkbox_models"))
FEATURE_PATH = os.getenv("KKBOX_FEATURE_PATH", "data/kkbox_processed/features/**/*.parquet")
FEAST_REPO = os.getenv("KKBOX_FEAST_REPO", "data/kkbox_feast")
DRIFT_REPORT_DIR = Path(os.getenv("KKBOX_DRIFT_REPORT_DIR", "data/kkbox_processed/drift_web"))
MAX_UINT64 = 2**64 - 1
# Physical ranges for manual scenarios; also keeps values far below the float32 limit.
FEATURE_BOUNDS = {
    "txn_count_30d": (0, 1_000), "paid_amount_30d": (0, 1_000_000), "cancel_count_90d": (0, 1_000),
    "days_since_last_txn": (0, 20_000), "last_auto_renew": (0, 1), "days_until_expiry": (-50_000, 50_000),
    "active_days_30d": (0, 30), "listening_secs_30d": (0, 30 * 86_400), "days_since_last_listen": (0, 20_000),
    "registration_tenure_days": (0, 20_000), "has_txn_history": (0, 1), "has_listening_history": (0, 1),
}
FLAG_FEATURES = {"last_auto_renew", "has_txn_history", "has_listening_history"}


class PredictionRequest(BaseModel):
    subscriber_key: str = Field(..., description="Pseudonymized 64-bit key as a decimal string")
    as_of_date: Literal["2017-01-31", "2017-02-28"]

    @field_validator("subscriber_key")
    @classmethod
    def valid_key(cls, value: str) -> str:
        if (not value or len(value) > 20 or not value.isascii() or not value.isdecimal()
                or (len(value) > 1 and value[0] == "0")):
            raise ValueError("subscriber_key must be a canonical decimal string")
        if int(value) > MAX_UINT64:
            raise ValueError("subscriber_key exceeds uint64 range")
        return value


class PredictionResponse(BaseModel):
    subscriber_key: str
    as_of_date: str
    prediction: int
    churn_probability: float
    risk_level: Literal["low", "medium", "high"]
    model_version: str
    feature_version: str
    prediction_mode: Literal["historical_replay"] = "historical_replay"


class ManualPredictionRequest(BaseModel):
    # Strict: true/false and "1" are rejected instead of silently becoming 1.0.
    features: dict[str, StrictFloat | None]

    @model_validator(mode="after")
    def valid_features(self):
        if set(self.features) != set(FEATURE_COLUMNS):
            raise ValueError("features must contain exactly the 12 KKBox model columns")
        if all(value is None for value in self.features.values()):
            raise ValueError("at least one feature value is required")
        if any(value is not None and not math.isfinite(value) for value in self.features.values()):
            raise ValueError("feature values must be finite numbers or null")
        for name, value in self.features.items():
            low, high = FEATURE_BOUNDS[name]
            if value is not None and not low <= value <= high:
                raise ValueError(f"{name} must be between {low} and {high}")
            if value is not None and name in FLAG_FEATURES and value not in (0, 1):
                raise ValueError(f"{name} must be 0 or 1")
        return self


class ManualPredictionResponse(BaseModel):
    prediction: int
    churn_probability: float
    risk_level: Literal["low", "medium", "high"]
    model_version: str
    feature_version: str
    prediction_mode: Literal["manual_scenario"] = "manual_scenario"


class FeatureResponse(BaseModel):
    subscriber_key: str
    as_of_date: str
    features: dict[str, float | None]
    missing_count: int
    feature_version: str


class BatchPredictionRequest(BaseModel):
    items: list[PredictionRequest] = Field(..., min_length=1, max_length=100)


class BatchPredictionItem(BaseModel):
    row: int
    subscriber_key: str
    as_of_date: str
    result: PredictionResponse | None = None
    error: str | None = None


class BatchPredictionResponse(BaseModel):
    total: int
    succeeded: int
    failed: int
    results: list[BatchPredictionItem]


@lru_cache(maxsize=1)
def load_model():
    metadata_path = MODEL_DIR / "model_metadata.json"
    if not metadata_path.exists():
        raise FileNotFoundError("KKBox model metadata is missing")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata["feature_columns"] != FEATURE_COLUMNS or metadata["feature_version"] != FEATURE_VERSION:
        raise RuntimeError("Training and serving feature contracts differ")
    if metadata["mode"] == "pilot" and os.getenv("KKBOX_ALLOW_PILOT") != "1":
        raise RuntimeError("Pilot model serving is disabled")
    if metadata["mode"] == "pilot":
        return joblib.load(MODEL_DIR / "pilot_model.joblib"), metadata
    import mlflow
    import mlflow.sklearn
    from mlflow.tracking import MlflowClient

    tracking_uri = os.getenv("MLFLOW_TRACKING_URI", f"sqlite:///{(MODEL_DIR / 'mlflow.db').resolve().as_posix()}")
    mlflow.set_tracking_uri(tracking_uri)
    version = MlflowClient().get_model_version_by_alias("KKBoxChurn", "champion")
    tags = version.tags or {}
    if tags.get("feature_version") != FEATURE_VERSION:
        raise RuntimeError("Champion model feature version differs from serving contract")
    metadata = {**metadata, "model_version": str(version.version),
                "classification_threshold": float(tags["classification_threshold"]),
                "risk_medium_threshold": float(tags["risk_medium_threshold"]),
                "risk_high_threshold": float(tags["risk_high_threshold"])}
    model = mlflow.sklearn.load_model(f"models:/KKBoxChurn/{version.version}")
    return model, metadata


def parquet_features(snapshot_key: str) -> list[float | None] | None:
    connection = duckdb.connect()
    try:
        columns = ", ".join(FEATURE_COLUMNS)
        rows = connection.execute(
            f"SELECT {columns} FROM read_parquet(?, hive_partitioning=true) WHERE snapshot_key = ? LIMIT 2",
            [FEATURE_PATH, snapshot_key],
        ).fetchall()
        if len(rows) > 1:
            raise RuntimeError("Duplicate snapshot key in processed feature output")
        return list(rows[0]) if rows else None
    finally:
        connection.close()


@lru_cache(maxsize=1)
def feast_store():
    from feast import FeatureStore
    return FeatureStore(repo_path=FEAST_REPO)


def feast_features(snapshot_key: str) -> list[float | None] | None:
    features = [f"kkbox_churn_features:{name}" for name in FEATURE_COLUMNS]
    result = feast_store().get_online_features(
        features=features, entity_rows=[{"snapshot_key": snapshot_key}]
    ).to_dict()
    values = [result.get(name, result.get(f"kkbox_churn_features:{name}", [None]))[0]
              for name in FEATURE_COLUMNS]
    return None if all(value is None for value in values) else values


app = FastAPI(title="KKBox Customer Churn API", version="1.0.0")
WEB_DIR = Path(__file__).resolve().parent / "web"
app.mount("/demo/assets", StaticFiles(directory=WEB_DIR), name="kkbox-demo-assets")


def require_api_key(value: str | None, env_name: str = "KKBOX_API_KEY") -> None:
    configured_key = os.getenv(env_name)
    if not configured_key:
        raise HTTPException(status_code=503, detail="API secret is not configured")
    if not value or not hmac.compare_digest(value, configured_key):
        raise HTTPException(status_code=401, detail="Invalid API key")


# Route dependencies run before body validation, so a missing key gets 401, not 422.
# APIKeyHeader also adds the "Authorize" button to /docs.
api_key_header = APIKeyHeader(name="x-api-key", auto_error=False)


def demo_key(value: str | None = Security(api_key_header)) -> None:
    require_api_key(value)


def admin_key(value: str | None = Security(api_key_header)) -> None:
    require_api_key(value, "KKBOX_ADMIN_API_KEY")


SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000", "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
DEMO_CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'")
EVIDENTLY_CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
                 "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; frame-ancestors 'none'")
RATE_LIMIT_PER_MINUTE = 60
# shortcut: in-memory counter is per process; fine for the single uvicorn worker, use Redis if scaled out.
_rate_window = {"minute": 0, "counts": {}}


_log_lock = threading.Lock()


def log_event(event: dict) -> None:
    """Append one JSON line for the monitor; a full disk must never fail a prediction."""
    # shortcut: one append-only file with no rotation; add logrotate on the VM when traffic grows.
    path = Path(os.getenv("KKBOX_EVENT_LOG", "data/kkbox_logs/api_events.jsonl"))
    line = json.dumps({"ts": round(time.time(), 3), **event}, separators=(",", ":"))
    try:
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except OSError:
        pass


def serving_version() -> str | None:
    # Read only an already-loaded model: logging must not trigger a slow MLflow load.
    if not load_model.cache_info().currsize:
        return None
    return str(load_model()[1]["model_version"])


@app.middleware("http")
async def protect(request: Request, call_next):
    started = time.perf_counter()
    if request.url.path.startswith("/v1/"):
        minute = int(time.time() // 60)
        if minute != _rate_window["minute"]:
            _rate_window.update(minute=minute, counts={})
        # Caddy overwrites X-Forwarded-For with the real client address.
        client = request.headers.get("x-forwarded-for", request.client.host if request.client else "")
        client = client.split(",")[0].strip()
        _rate_window["counts"][client] = _rate_window["counts"].get(client, 0) + 1
        if _rate_window["counts"][client] > RATE_LIMIT_PER_MINUTE:
            log_event({"event": "request", "path": request.url.path, "status": 429,
                       "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                       "model_version": serving_version()})
            return JSONResponse({"detail": "Too many requests"}, status_code=429, headers={"Retry-After": "60"})
    try:
        response = await call_next(request)
    except Exception:
        if request.url.path.startswith("/v1/"):
            log_event({"event": "request", "path": request.url.path, "status": 500,
                       "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                       "model_version": serving_version()})
        raise
    if request.url.path.startswith("/v1/"):
        log_event({"event": "request", "path": request.url.path, "status": response.status_code,
                   "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                   "model_version": serving_version()})
    response.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith("/v1/"):
        response.headers["Cache-Control"] = "no-store"
    if request.url.path == "/demo/drift/evidently":
        response.headers["Content-Security-Policy"] = EVIDENTLY_CSP
    elif request.url.path.startswith("/demo"):  # /docs needs the Swagger CDN, so CSP stays on the demo only
        response.headers["Content-Security-Policy"] = DEMO_CSP
    return response


def score(probability: float, metadata: dict) -> tuple[int, str]:
    """Return (prediction, risk_level); "high" never starts below the churn threshold."""
    threshold = metadata["classification_threshold"]
    high = max(metadata["risk_high_threshold"], threshold)
    risk_level = ("high" if probability >= high else
                  "medium" if probability >= metadata["risk_medium_threshold"] else "low")
    return int(probability >= threshold), risk_level


@app.get("/demo", include_in_schema=False)
def demo():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/demo/drift", include_in_schema=False)
def drift_page():
    return FileResponse(WEB_DIR / "drift.html")


def drift_artifact(filename: str, media_type: str) -> FileResponse:
    path = DRIFT_REPORT_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=503, detail="Drift report has not been generated")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-cache"})


@app.get("/demo/drift/data", include_in_schema=False)
def drift_data():
    return drift_artifact("summary.json", "application/json")


@app.get("/demo/drift/evidently", include_in_schema=False)
def evidently_report():
    return drift_artifact("evidently.html", "text/html")


@app.get("/health")
def health():
    try:
        _, metadata = load_model()
        return {"status": "ready", "model_version": str(metadata["model_version"]),
                "mode": metadata["mode"]}
    except Exception:
        return {"status": "degraded", "reason": "Model unavailable"}


@app.post("/v1/predictions", response_model=PredictionResponse, dependencies=[Depends(demo_key)])
def predict(payload: PredictionRequest, x_api_key: str | None = Header(default=None)):
    require_api_key(x_api_key)
    if payload.as_of_date not in ALLOWED_CUTOFFS:
        raise HTTPException(status_code=422, detail="Unsupported cutoff")
    try:
        model, metadata = load_model()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Model unavailable") from exc
    snapshot_key = f"{payload.subscriber_key}|{payload.as_of_date}"
    backend = os.getenv("KKBOX_FEATURE_BACKEND", "feast")
    try:
        values = parquet_features(snapshot_key) if backend == "parquet" else feast_features(snapshot_key)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Feature store unavailable") from exc
    if values is None:
        raise HTTPException(status_code=404, detail="No feature snapshot for this ID and cutoff")
    vector = np.array([[np.nan if value is None else float(value) for value in values]], dtype=np.float32)
    probability = float(model.predict_proba(vector)[0, 1])
    prediction, risk_level = score(probability, metadata)
    # Key + cutoff let the monitor join real labels later; features feed production drift checks.
    log_event({"event": "prediction", "mode": "historical_replay",
               "model_version": str(metadata["model_version"]),
               "subscriber_key": payload.subscriber_key, "as_of_date": payload.as_of_date,
               "probability": round(probability, 6), "prediction": prediction,
               "features": {name: None if value is None else float(value)
                            for name, value in zip(FEATURE_COLUMNS, values)}})
    return PredictionResponse(
        subscriber_key=payload.subscriber_key,
        as_of_date=payload.as_of_date,
        prediction=prediction,
        churn_probability=round(probability, 6), risk_level=risk_level,
        model_version=str(metadata["model_version"]), feature_version=FEATURE_VERSION,
    )


@app.post("/v1/features", response_model=FeatureResponse, dependencies=[Depends(demo_key)])
def inspect_features(payload: PredictionRequest, x_api_key: str | None = Header(default=None)):
    require_api_key(x_api_key)
    snapshot_key = f"{payload.subscriber_key}|{payload.as_of_date}"
    backend = os.getenv("KKBOX_FEATURE_BACKEND", "feast")
    try:
        values = parquet_features(snapshot_key) if backend == "parquet" else feast_features(snapshot_key)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Feature store unavailable") from exc
    if values is None:
        raise HTTPException(status_code=404, detail="No feature snapshot for this ID and cutoff")
    return FeatureResponse(subscriber_key=payload.subscriber_key, as_of_date=payload.as_of_date,
                           features=dict(zip(FEATURE_COLUMNS, values)),
                           missing_count=sum(value is None for value in values),
                           feature_version=FEATURE_VERSION)


@app.post("/v1/predictions/manual", response_model=ManualPredictionResponse,
          dependencies=[Depends(demo_key)])
def predict_manual(payload: ManualPredictionRequest, x_api_key: str | None = Header(default=None)):
    require_api_key(x_api_key)
    try:
        model, metadata = load_model()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Model unavailable") from exc
    vector = np.array([[np.nan if payload.features[name] is None else payload.features[name]
                        for name in FEATURE_COLUMNS]], dtype=np.float32)
    probability = float(model.predict_proba(vector)[0, 1])
    prediction, risk_level = score(probability, metadata)
    # Manual inputs are invented scenarios, so they stay out of drift (no features logged).
    log_event({"event": "prediction", "mode": "manual_scenario",
               "model_version": str(metadata["model_version"]),
               "probability": round(probability, 6), "prediction": prediction})
    return ManualPredictionResponse(prediction=prediction,
                                    churn_probability=round(probability, 6), risk_level=risk_level,
                                    model_version=str(metadata["model_version"]),
                                    feature_version=FEATURE_VERSION)


@app.post("/v1/predictions/batch", response_model=BatchPredictionResponse,
          dependencies=[Depends(demo_key)])
def predict_batch(payload: BatchPredictionRequest, x_api_key: str | None = Header(default=None)):
    require_api_key(x_api_key)
    results = []
    for row, item in enumerate(payload.items, start=1):
        try:
            result = predict(item, x_api_key)
            results.append(BatchPredictionItem(row=row, subscriber_key=item.subscriber_key,
                                               as_of_date=item.as_of_date, result=result))
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            results.append(BatchPredictionItem(row=row, subscriber_key=item.subscriber_key,
                                               as_of_date=item.as_of_date, error="No feature snapshot"))
    succeeded = sum(item.result is not None for item in results)
    return BatchPredictionResponse(total=len(results), succeeded=succeeded,
                                   failed=len(results) - succeeded, results=results)


@app.post("/v1/model/reload", include_in_schema=False, dependencies=[Depends(admin_key)])
def reload_champion(x_api_key: str | None = Header(default=None)):
    # Separate admin secret: the demo key is shared with the audience.
    require_api_key(x_api_key, "KKBOX_ADMIN_API_KEY")
    load_model.cache_clear()
    try:
        _, metadata = load_model()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Champion model unavailable") from exc
    return {"status": "ready", "model_version": str(metadata["model_version"])}
