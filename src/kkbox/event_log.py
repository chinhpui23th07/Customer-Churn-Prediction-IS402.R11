"""API event log: one JSON line per /v1 request and prediction, read by src/kkbox/monitor.py."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from fastapi import Request

from src.kkbox import serving_store
from src.kkbox.contract import FEATURE_COLUMNS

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


def log_prediction(mode: str, metadata: dict, probability: float, prediction: int, *,
                   subscriber_key: str | None = None, as_of_date: str | None = None,
                   values: list | None = None) -> None:
    event = {"event": "prediction", "mode": mode, "model_version": str(metadata["model_version"]),
             "probability": round(probability, 6), "prediction": prediction}
    if values is not None:
        # Key + cutoff let the monitor join real labels later; features feed production drift checks.
        event.update(subscriber_key=subscriber_key, as_of_date=as_of_date,
                     features={name: None if value is None else float(value)
                               for name, value in zip(FEATURE_COLUMNS, values)})
    log_event(event)


def serving_version() -> str | None:
    # Read only an already-loaded model: logging must not trigger a slow model load.
    cached = serving_store._MODEL_CACHE
    return str(cached[2]["model_version"]) if cached else None


async def log_requests(request: Request, call_next):
    """HTTP middleware; register it last so it is outermost and also sees 401/413/429 from the guard."""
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
