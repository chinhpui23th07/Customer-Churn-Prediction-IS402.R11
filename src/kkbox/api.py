"""Historical KKBox churn API using the same feature columns as training."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from src.kkbox.contract import ALLOWED_CUTOFFS, FEATURE_COLUMNS, FEATURE_VERSION
from src.kkbox.schemas import (
    FEATURE_BOUNDS,
    MAX_UINT64,
    BatchPredictionItem,
    BatchPredictionRequest,
    BatchPredictionResponse,
    FeatureResponse,
    ManualPredictionRequest,
    ManualPredictionResponse,
    PredictionRequest,
    PredictionResponse,
)
from src.kkbox.security import (
    RequestGuardMiddleware,
    SecurityHeadersMiddleware,
    api_key_scheme,
    get_allowed_origins,
    require_admin_api_key,
    require_api_key,
    reset_rate_limiter,
    validation_exception_handler,
)
from src.kkbox import serving_store
from src.kkbox.serving_store import (
    check_feature_backend_ready,
    classify_probability,
    clear_feast_cache,
    clear_model_cache,
    feast_features_batch,
    get_cached_model,
    get_feast_store,
    parquet_features_batch,
    predict_probabilities_batch,
    predict_probability_single,
    reload_model_atomic,
)

_INIT_MODEL_DIR = Path(os.getenv("KKBOX_MODEL_DIR", "data/kkbox_models"))
_INIT_FEATURE_PATH = os.getenv("KKBOX_FEATURE_PATH", "data/kkbox_processed/features/**/*.parquet")
_INIT_FEAST_REPO = os.getenv("KKBOX_FEAST_REPO", "data/kkbox_feast")
_INIT_DRIFT_REPORT_DIR = Path(os.getenv("KKBOX_DRIFT_REPORT_DIR", "data/kkbox_processed/drift_web"))

MODEL_DIR = _INIT_MODEL_DIR
FEATURE_PATH = _INIT_FEATURE_PATH
FEAST_REPO = _INIT_FEAST_REPO
DRIFT_REPORT_DIR = _INIT_DRIFT_REPORT_DIR
score = classify_probability


def _resolve_model_dir() -> Path:
    if MODEL_DIR != _INIT_MODEL_DIR:
        return Path(MODEL_DIR)
    env_dir = os.getenv("KKBOX_MODEL_DIR")
    return Path(env_dir) if env_dir else Path(MODEL_DIR)


def _resolve_feature_path() -> str:
    if FEATURE_PATH != _INIT_FEATURE_PATH:
        return str(FEATURE_PATH)
    return os.getenv("KKBOX_FEATURE_PATH", FEATURE_PATH)


def _resolve_feast_repo() -> str:
    if FEAST_REPO != _INIT_FEAST_REPO:
        return str(FEAST_REPO)
    return os.getenv("KKBOX_FEAST_REPO", FEAST_REPO)


def load_model() -> tuple[Any, dict[str, Any]]:
    return get_cached_model(_resolve_model_dir)


load_model.cache_clear = clear_model_cache  # type: ignore[attr-defined]


def feast_store() -> Any:
    return get_feast_store(_resolve_feast_repo)


feast_store.cache_clear = clear_feast_cache  # type: ignore[attr-defined]


def parquet_features(snapshot_key: str) -> list[float | None] | None:
    return parquet_features_batch([snapshot_key], _resolve_feature_path()).get(snapshot_key)


def feast_features(snapshot_key: str) -> list[float | None] | None:
    return feast_features_batch([snapshot_key], _resolve_feast_repo).get(snapshot_key)


def _lookup_batch(snapshot_keys: list[str]) -> dict[str, list[float | None] | None]:
    backend = os.getenv("KKBOX_FEATURE_BACKEND", "feast")
    if backend == "parquet":
        return parquet_features_batch(snapshot_keys, _resolve_feature_path())
    if backend == "feast":
        return feast_features_batch(snapshot_keys, _resolve_feast_repo)
    raise RuntimeError(f"Unsupported feature backend: {backend}")


def _lookup_single(snapshot_key: str) -> list[float | None] | None:
    backend = os.getenv("KKBOX_FEATURE_BACKEND", "feast")
    if backend == "parquet":
        return parquet_features(snapshot_key)
    if backend == "feast":
        return feast_features(snapshot_key)
    raise RuntimeError(f"Unsupported feature backend: {backend}")


def _feature_backend_ready() -> tuple[bool, str]:
    backend = os.getenv("KKBOX_FEATURE_BACKEND", "feast")
    return check_feature_backend_ready(backend, _resolve_feature_path(), _resolve_feast_repo())


app = FastAPI(title="KKBox Customer Churn API", version="1.1.0")
app.add_exception_handler(RequestValidationError, validation_exception_handler)
# Starlette executes middleware in LIFO order:
# Outer: SecurityHeadersMiddleware -> Middle: CORSMiddleware -> Inner: RequestGuardMiddleware
app.add_middleware(RequestGuardMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key"],
)
app.add_middleware(SecurityHeadersMiddleware)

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
    # Read only an already-loaded model: logging must not trigger a slow model load.
    cached = serving_store._MODEL_CACHE
    return str(cached[2]["model_version"]) if cached else None


@app.middleware("http")
async def log_requests(request: Request, call_next):
    # Registered last, so it is the outermost layer and also sees 401/413/429 from the guard.
    if not request.url.path.startswith("/v1/"):
        return await call_next(request)
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        log_event({"event": "request", "path": request.url.path, "status": status,
                   "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                   "model_version": serving_version()})

WEB_DIR = Path(__file__).resolve().parent / "web"
app.mount("/demo/assets", StaticFiles(directory=WEB_DIR), name="kkbox-demo-assets")


@app.get("/", include_in_schema=False)
def root_redirect():
    return RedirectResponse(url="/demo", status_code=307)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(WEB_DIR / "favicon.svg", media_type="image/svg+xml")


@app.get("/demo", include_in_schema=False)
def demo():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/demo/drift", include_in_schema=False)
def drift_page():
    return FileResponse(WEB_DIR / "drift.html")


def _resolve_drift_dir() -> Path:
    if DRIFT_REPORT_DIR != _INIT_DRIFT_REPORT_DIR:
        return Path(DRIFT_REPORT_DIR)
    env_dir = os.getenv("KKBOX_DRIFT_REPORT_DIR")
    return Path(env_dir) if env_dir else Path(DRIFT_REPORT_DIR)


def _drift_artifact(filename: str, media_type: str) -> FileResponse:
    path = _resolve_drift_dir() / filename
    if not path.is_file():
        raise HTTPException(status_code=503, detail="Drift report has not been generated")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-cache"})


@app.get("/demo/drift/data", include_in_schema=False)
def drift_data():
    return _drift_artifact("summary.json", "application/json")


@app.get("/demo/drift/evidently", include_in_schema=False)
def evidently_report():
    return _drift_artifact("evidently.html", "text/html")


@app.get("/health")
@app.get("/v1/health")
def health():
    try:
        _, metadata = load_model()
        return {
            "status": "ready",
            "model_version": str(metadata["model_version"]),
            "mode": metadata["mode"],
        }
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "reason": "Model unavailable"},
        )


@app.get("/ready")
@app.get("/v1/ready")
def readiness():
    try:
        _, metadata = load_model()
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "reason": "Model unavailable"},
        )
    store_ok, backend = _feature_backend_ready()
    if not store_ok:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "reason": "Feature store unavailable"},
        )
    return {
        "status": "ready",
        "model_version": str(metadata["model_version"]),
        "mode": metadata["mode"],
        "feature_backend": backend,
    }


@app.post("/v1/predictions", response_model=PredictionResponse)
def predict(
    payload: PredictionRequest,
    x_api_key: str | None = Security(api_key_scheme),
):
    require_api_key(x_api_key)
    if payload.as_of_date not in ALLOWED_CUTOFFS:
        raise HTTPException(status_code=422, detail="Unsupported cutoff")
    try:
        model, metadata = load_model()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Model unavailable") from exc
    snapshot_key = f"{payload.subscriber_key}|{payload.as_of_date}"
    try:
        values = _lookup_single(snapshot_key)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Feature store unavailable") from exc
    if values is None:
        raise HTTPException(status_code=404, detail="No feature snapshot for this ID and cutoff")
    try:
        probability = predict_probability_single(model, values)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Prediction failed") from exc
    prediction, risk_level = classify_probability(probability, metadata)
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
        churn_probability=round(probability, 6),
        risk_level=risk_level,
        model_version=str(metadata["model_version"]),
        feature_version=FEATURE_VERSION,
    )


@app.post("/v1/features", response_model=FeatureResponse)
def inspect_features(
    payload: PredictionRequest,
    x_api_key: str | None = Security(api_key_scheme),
):
    require_api_key(x_api_key)
    snapshot_key = f"{payload.subscriber_key}|{payload.as_of_date}"
    try:
        values = _lookup_single(snapshot_key)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Feature store unavailable") from exc
    if values is None:
        raise HTTPException(status_code=404, detail="No feature snapshot for this ID and cutoff")
    return FeatureResponse(
        subscriber_key=payload.subscriber_key,
        as_of_date=payload.as_of_date,
        features=dict(zip(FEATURE_COLUMNS, values)),
        missing_count=sum(value is None for value in values),
        feature_version=FEATURE_VERSION,
    )


@app.post("/v1/predictions/manual", response_model=ManualPredictionResponse)
def predict_manual(
    payload: ManualPredictionRequest,
    x_api_key: str | None = Security(api_key_scheme),
):
    require_api_key(x_api_key)
    try:
        model, metadata = load_model()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Model unavailable") from exc
    values = [payload.features[name] for name in FEATURE_COLUMNS]
    try:
        probability = predict_probability_single(model, values)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Prediction failed") from exc
    prediction, risk_level = classify_probability(probability, metadata)
    # Manual inputs are invented scenarios, so they stay out of drift (no features logged).
    log_event({"event": "prediction", "mode": "manual_scenario",
               "model_version": str(metadata["model_version"]),
               "probability": round(probability, 6), "prediction": prediction})
    return ManualPredictionResponse(
        prediction=prediction,
        churn_probability=round(probability, 6),
        risk_level=risk_level,
        model_version=str(metadata["model_version"]),
        feature_version=FEATURE_VERSION,
    )


@app.post("/v1/predictions/batch", response_model=BatchPredictionResponse)
def predict_batch(
    payload: BatchPredictionRequest,
    x_api_key: str | None = Security(api_key_scheme),
):
    require_api_key(x_api_key)
    try:
        model, metadata = load_model()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Model unavailable") from exc

    keys = [f"{item.subscriber_key}|{item.as_of_date}" for item in payload.items]
    try:
        lookup = _lookup_batch(keys)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Feature store unavailable") from exc

    valid_indices: list[int] = []
    valid_rows: list[list[float | None]] = []
    for idx, key in enumerate(keys):
        values = lookup.get(key)
        if values is not None:
            valid_indices.append(idx)
            valid_rows.append(values)

    scored = predict_probabilities_batch(model, valid_rows)
    prob_by_idx = dict(zip(valid_indices, scored))

    results: list[BatchPredictionItem] = []
    for idx, item in enumerate(payload.items):
        row_num = idx + 1
        key = keys[idx]
        if lookup.get(key) is None:
            results.append(BatchPredictionItem(
                row=row_num, subscriber_key=item.subscriber_key,
                as_of_date=item.as_of_date, error="No feature snapshot",
            ))
            continue
        probability = prob_by_idx.get(idx)
        if probability is None:
            results.append(BatchPredictionItem(
                row=row_num, subscriber_key=item.subscriber_key,
                as_of_date=item.as_of_date, error="Invalid feature vector",
            ))
            continue
        prediction, risk_level = classify_probability(probability, metadata)
        results.append(BatchPredictionItem(
            row=row_num,
            subscriber_key=item.subscriber_key,
            as_of_date=item.as_of_date,
            result=PredictionResponse(
                subscriber_key=item.subscriber_key,
                as_of_date=item.as_of_date,
                prediction=prediction,
                churn_probability=round(probability, 6),
                risk_level=risk_level,
                model_version=str(metadata["model_version"]),
                feature_version=FEATURE_VERSION,
            ),
        ))
    succeeded = sum(item.result is not None for item in results)
    return BatchPredictionResponse(
        total=len(results),
        succeeded=succeeded,
        failed=len(results) - succeeded,
        results=results,
    )


@app.post("/v1/model/reload", include_in_schema=False)
def reload_champion(x_api_key: str | None = Security(api_key_scheme)):
    require_admin_api_key(x_api_key)
    try:
        _, metadata = reload_model_atomic(_resolve_model_dir)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Champion model unavailable") from exc
    return {"status": "ready", "model_version": str(metadata["model_version"])}


__all__ = [
    "app", "MAX_UINT64", "MODEL_DIR", "FEATURE_PATH", "FEAST_REPO",
    "DRIFT_REPORT_DIR", "FEATURE_BOUNDS", "score",
    "PredictionRequest", "PredictionResponse", "ManualPredictionRequest",
    "ManualPredictionResponse", "FeatureResponse", "BatchPredictionRequest",
    "BatchPredictionItem", "BatchPredictionResponse",
    "load_model", "feast_store", "parquet_features", "feast_features",
    "predict", "inspect_features", "predict_manual", "predict_batch",
    "reload_champion", "reset_rate_limiter",
]
