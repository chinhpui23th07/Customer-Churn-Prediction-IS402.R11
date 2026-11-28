"""Thread-safe model cache, monotonic thresholds, and batched Feast/Parquet lookups."""

from __future__ import annotations

import glob
import json
import math
import os
import threading
from pathlib import Path
from typing import Any, Callable

import duckdb
import joblib
import numpy as np
import yaml

from src.kkbox.contract import FEATURE_COLUMNS, FEATURE_VERSION

_MODEL_LOCK = threading.RLock()
_FEAST_LOCK = threading.RLock()
_MODEL_CACHE: tuple[tuple[str, str], Any, dict[str, Any]] | None = None
_FEAST_CACHE: tuple[str, Any] | None = None


_SQLITE_MAGIC = b"SQLite format 3\x00"
_PARQUET_MAGIC = b"PAR1"


def _is_valid_sqlite_file(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size < 100:
            return False
        with path.open("rb") as handle:
            return handle.read(16) == _SQLITE_MAGIC
    except OSError:
        return False


def _is_valid_parquet_file(path: Path) -> bool:
    try:
        if not path.is_file() or path.suffix.lower() != ".parquet":
            return False
        size = path.stat().st_size
        if size < 12:
            return False
        with path.open("rb") as handle:
            head = handle.read(4)
            handle.seek(size - 4)
            tail = handle.read(4)
        return head == _PARQUET_MAGIC and tail == _PARQUET_MAGIC
    except OSError:
        return False


def _is_non_empty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _is_valid_feast_file_registry(path: Path) -> bool:
    """Validate that a Feast file-backed registry is a non-empty, parseable Registry protobuf."""
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
        raw = path.read_bytes()
    except OSError:
        return False
    try:
        from google.protobuf.message import DecodeError
        from feast.protos.feast.core.Registry_pb2 import Registry as RegistryProto

        reg = RegistryProto()
        reg.ParseFromString(raw)
    except (DecodeError, Exception):
        return False
    return bool(
        reg.entities
        or reg.feature_views
        or reg.data_sources
        or reg.registry_schema_version
        or reg.version_id
        or reg.project_metadata
        or getattr(reg, "projects", None)
        or getattr(reg, "project", None)
    )


def normalize_thresholds(metadata: dict[str, Any]) -> dict[str, Any]:
    """Enforce finite 0 < risk_medium <= classification <= risk_high <= 1.0."""
    raw_cls = float(metadata["classification_threshold"])
    if not math.isfinite(raw_cls):
        raw_cls = 0.5
    cls_thr = max(1e-6, min(1.0, raw_cls))

    raw_high = float(metadata["risk_high_threshold"])
    if not math.isfinite(raw_high):
        raw_high = cls_thr
    high_thr = min(1.0, max(raw_high, cls_thr))

    raw_med = float(metadata["risk_medium_threshold"])
    if (
        not math.isfinite(raw_med)
        or raw_med <= 0.0
        or raw_med > cls_thr
        or (raw_med >= high_thr and high_thr > 0.0)
    ):
        med_thr = cls_thr * 0.6
    else:
        med_thr = raw_med
    return {
        **metadata,
        "classification_threshold": cls_thr,
        "risk_medium_threshold": med_thr,
        "risk_high_threshold": high_thr,
    }


def check_feature_backend_ready(
    backend: str, feature_path: str, feast_repo: str
) -> tuple[bool, str]:
    """Verify valid Parquet files or Feast registry + SQLite online store exist on disk."""
    if backend == "parquet":
        if any(ch in feature_path for ch in "*?["):
            matches = glob.glob(feature_path, recursive=True)
            return any(_is_valid_parquet_file(Path(m)) for m in matches), backend
        target = Path(feature_path)
        if target.is_dir():
            return any(_is_valid_parquet_file(p) for p in target.rglob("*.parquet")), backend
        return _is_valid_parquet_file(target), backend
    if backend != "feast":
        return False, backend
    repo = Path(feast_repo)
    cfg_path = repo / "feature_store.yaml"
    if not _is_non_empty_file(cfg_path):
        return False, backend
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, ValueError):
        return False, backend
    if not isinstance(cfg, dict):
        return False, backend
    registry_cfg = cfg.get("registry", "data/registry.db")
    registry_raw = registry_cfg.get("path") if isinstance(registry_cfg, dict) else registry_cfg
    registry_type = registry_cfg.get("registry_type", "file") if isinstance(registry_cfg, dict) else "file"
    online_cfg = cfg.get("online_store")
    if online_cfg is None:
        online_raw, online_type = "data/online_store.db", "sqlite"
    elif isinstance(online_cfg, dict):
        online_raw = online_cfg.get("path", "data/online_store.db")
        online_type = str(online_cfg.get("type", "sqlite")).lower()
    else:
        return False, backend
    if not isinstance(registry_raw, str) or not registry_raw.strip():
        return False, backend
    if not isinstance(online_raw, str) or not online_raw.strip():
        return False, backend
    registry_path = Path(registry_raw)
    if not registry_path.is_absolute():
        registry_path = repo / registry_path
    online_path = Path(online_raw)
    if not online_path.is_absolute():
        online_path = repo / online_path
    reg_type = str(registry_type).lower()
    if reg_type == "sql":
        reg_ok = _is_valid_sqlite_file(registry_path)
    elif reg_type == "file":
        reg_ok = _is_valid_feast_file_registry(registry_path)
    else:
        reg_ok = _is_non_empty_file(registry_path)
    online_ok = (
        _is_valid_sqlite_file(online_path)
        if online_type == "sqlite"
        else _is_non_empty_file(online_path)
    )
    return reg_ok and online_ok, backend


def classify_probability(probability: float, metadata: dict[str, Any]) -> tuple[int, str]:
    norm = normalize_thresholds(metadata)
    prediction = int(probability >= norm["classification_threshold"])
    if probability >= norm["risk_high_threshold"]:
        risk = "high"
    elif probability >= norm["risk_medium_threshold"]:
        risk = "medium"
    else:
        risk = "low"
    return prediction, risk


def _clean_feature_value(value: Any) -> float | None:
    if value is None:
        return None
    numeric = float(value)
    return None if not math.isfinite(numeric) else numeric


def _load_model_uncached(model_dir: Path) -> tuple[Any, dict[str, Any]]:
    metadata_path = model_dir / "model_metadata.json"
    if not metadata_path.exists():
        raise FileNotFoundError("KKBox model metadata is missing")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if (
        metadata.get("feature_columns") != FEATURE_COLUMNS
        or metadata.get("feature_version") != FEATURE_VERSION
    ):
        raise RuntimeError("Training and serving feature contracts differ")
    if metadata.get("mode") == "pilot" and os.getenv("KKBOX_ALLOW_PILOT") != "1":
        raise RuntimeError("Pilot model serving is disabled")
    if metadata.get("mode") == "pilot":
        model = joblib.load(model_dir / "pilot_model.joblib")
        return model, normalize_thresholds(metadata)

    import mlflow
    import mlflow.sklearn
    from mlflow.tracking import MlflowClient

    tracking_uri = os.getenv(
        "MLFLOW_TRACKING_URI",
        f"sqlite:///{(model_dir / 'mlflow.db').resolve().as_posix()}",
    )
    mlflow.set_tracking_uri(tracking_uri)
    version = MlflowClient().get_model_version_by_alias("KKBoxChurn", "champion")
    tags = version.tags or {}
    if tags.get("feature_version") != FEATURE_VERSION:
        raise RuntimeError("Champion model feature version differs from serving contract")
    merged = {
        **metadata,
        "model_version": str(version.version),
        "classification_threshold": float(tags["classification_threshold"]),
        "risk_medium_threshold": float(tags["risk_medium_threshold"]),
        "risk_high_threshold": float(tags["risk_high_threshold"]),
    }
    model = mlflow.sklearn.load_model(f"models:/KKBoxChurn/{version.version}")
    return model, normalize_thresholds(merged)


def get_cached_model(resolve_model_dir: Callable[[], Path]) -> tuple[Any, dict[str, Any]]:
    global _MODEL_CACHE
    model_dir = resolve_model_dir()
    cache_key = (str(model_dir.resolve()), os.getenv("MLFLOW_TRACKING_URI", ""))
    with _MODEL_LOCK:
        if _MODEL_CACHE is None or _MODEL_CACHE[0] != cache_key:
            model, metadata = _load_model_uncached(model_dir)
            _MODEL_CACHE = (cache_key, model, metadata)
        return _MODEL_CACHE[1], _MODEL_CACHE[2]


def clear_model_cache() -> None:
    global _MODEL_CACHE
    with _MODEL_LOCK:
        _MODEL_CACHE = None


def reload_model_atomic(resolve_model_dir: Callable[[], Path]) -> tuple[Any, dict[str, Any]]:
    """Load fresh model first; preserve previous cached model if reload fails."""
    global _MODEL_CACHE
    model_dir = resolve_model_dir()
    cache_key = (str(model_dir.resolve()), os.getenv("MLFLOW_TRACKING_URI", ""))
    with _MODEL_LOCK:
        model, metadata = _load_model_uncached(model_dir)
        _MODEL_CACHE = (cache_key, model, metadata)
        clear_feast_cache()
        return model, metadata


def get_feast_store(resolve_repo: Callable[[], str]) -> Any:
    global _FEAST_CACHE
    repo = resolve_repo()
    with _FEAST_LOCK:
        if _FEAST_CACHE is None or _FEAST_CACHE[0] != repo:
            from feast import FeatureStore

            _FEAST_CACHE = (repo, FeatureStore(repo_path=repo))
        return _FEAST_CACHE[1]


def clear_feast_cache() -> None:
    global _FEAST_CACHE
    with _FEAST_LOCK:
        _FEAST_CACHE = None


def parquet_features_batch(
    snapshot_keys: list[str], feature_path: str
) -> dict[str, list[float | None] | None]:
    if not snapshot_keys:
        return {}
    unique_keys = list(dict.fromkeys(snapshot_keys))
    connection = duckdb.connect()
    try:
        connection.execute("SET memory_limit='1GB'")
        columns = ", ".join(FEATURE_COLUMNS)
        placeholders = ", ".join("?" for _ in unique_keys)
        rows = connection.execute(
            f"SELECT snapshot_key, {columns} FROM read_parquet(?, hive_partitioning=true) "
            f"WHERE snapshot_key IN ({placeholders})",
            [feature_path, *unique_keys],
        ).fetchall()
    finally:
        connection.close()

    found: dict[str, list[float | None] | None] = {key: None for key in unique_keys}
    seen_counts: dict[str, int] = {}
    for row in rows:
        key = str(row[0])
        seen_counts[key] = seen_counts.get(key, 0) + 1
        if seen_counts[key] > 1:
            raise RuntimeError(f"Duplicate snapshot key in processed feature output: {key}")
        cleaned = [_clean_feature_value(val) for val in row[1:]]
        found[key] = None if all(val is None for val in cleaned) else cleaned
    return found


def feast_features_batch(
    snapshot_keys: list[str], resolve_repo: Callable[[], str]
) -> dict[str, list[float | None] | None]:
    if not snapshot_keys:
        return {}
    unique_keys = list(dict.fromkeys(snapshot_keys))
    feature_refs = [f"kkbox_churn_features:{name}" for name in FEATURE_COLUMNS]
    with _FEAST_LOCK:
        store = get_feast_store(resolve_repo)
        response = store.get_online_features(
            features=feature_refs,
            entity_rows=[{"snapshot_key": key} for key in unique_keys],
        ).to_dict()

    returned_keys = [str(k) for k in response.get("snapshot_key", unique_keys)]
    col_arrays = [
        response.get(name, response.get(f"kkbox_churn_features:{name}", [None] * len(returned_keys)))
        for name in FEATURE_COLUMNS
    ]
    found: dict[str, list[float | None] | None] = {key: None for key in unique_keys}
    for idx, key in enumerate(returned_keys):
        cleaned = [_clean_feature_value(arr[idx]) for arr in col_arrays]
        found[key] = None if all(val is None for val in cleaned) else cleaned
    return found


def predict_probability_single(model: Any, values: list[float | None]) -> float:
    if all(val is None for val in values):
        raise ValueError("All feature values are missing")
    vector = np.array(
        [[np.nan if val is None else float(val) for val in values]],
        dtype=np.float32,
    )
    probability = float(model.predict_proba(vector)[0, 1])
    if not math.isfinite(probability):
        raise ValueError("Model returned non-finite probability")
    return min(max(probability, 0.0), 1.0)


def predict_probabilities_batch(
    model: Any, rows: list[list[float | None]]
) -> list[float | None]:
    """Run one vectorized predict_proba call; reject all-None rows and fall back per-row on error."""
    if not rows:
        return []
    out: list[float | None] = [None] * len(rows)
    valid_indices = [idx for idx, row in enumerate(rows) if not all(val is None for val in row)]
    if not valid_indices:
        return out
    valid_rows = [rows[idx] for idx in valid_indices]
    matrix = np.array(
        [[np.nan if val is None else float(val) for val in row] for row in valid_rows],
        dtype=np.float32,
    )
    try:
        probs = model.predict_proba(matrix)[:, 1]
        for idx, raw in zip(valid_indices, probs):
            val = float(raw)
            out[idx] = min(max(val, 0.0), 1.0) if math.isfinite(val) else None
        return out
    except Exception:
        for idx, row in zip(valid_indices, valid_rows):
            try:
                out[idx] = predict_probability_single(model, row)
            except Exception:
                out[idx] = None
        return out
