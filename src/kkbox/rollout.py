"""After training promotes a new champion, reload the API, smoke-test it, and roll the alias back on failure."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from src.kkbox.contract import FEATURE_COLUMNS

# Zero is inside every FEATURE_BOUNDS range, so the manual endpoint must accept it.
SMOKE_FEATURES = {name: 0.0 for name in FEATURE_COLUMNS}


def call(api_url: str, path: str, key: str | None = None, body: dict | None = None) -> dict:
    """GET when `body` is None, otherwise POST it as JSON."""
    request = urllib.request.Request(
        api_url.rstrip("/") + path, method="GET" if body is None else "POST",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **({"x-api-key": key} if key else {})})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def smoke_test(api_url: str, expected_version: str, admin_key: str, demo_key: str) -> str | None:
    """Return None when the API serves `expected_version` correctly, else the reason it does not."""
    try:
        reloaded = call(api_url, "/v1/model/reload", admin_key, {})
        if reloaded.get("model_version") != expected_version:
            return f"reload serves {reloaded.get('model_version')}, expected {expected_version}"
        health = call(api_url, "/health")
        if health.get("status") != "ready" or health.get("model_version") != expected_version:
            return f"health is {health}"
        result = call(api_url, "/v1/predictions/manual", demo_key, {"features": SMOKE_FEATURES})
        if result.get("model_version") != expected_version or not 0 <= result.get("churn_probability", -1) <= 1:
            return f"manual prediction returned {result}"
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return f"request failed: {exc}"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("docs/experiments/kkbox_model_report.json"))
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    promotion = json.loads(args.report.read_text(encoding="utf-8")).get("promotion")
    if not promotion or promotion["decision"] != "promoted":
        print("KEPT_CHAMPION", json.dumps(promotion))
        return
    admin_key, demo_key = os.environ["KKBOX_ADMIN_API_KEY"], os.environ["KKBOX_API_KEY"]
    failure = smoke_test(args.api_url, promotion["candidate_version"], admin_key, demo_key)
    if failure is None:
        print("ROLLOUT_OK", promotion["candidate_version"])
        return
    print("ROLLOUT_FAILED", failure)
    previous = promotion["previous_champion_version"]
    if previous is None:
        sys.exit("No earlier champion to roll back to; the API stays on the new version.")
    import mlflow
    from mlflow.tracking import MlflowClient

    model_dir = Path(os.getenv("KKBOX_MODEL_DIR", "data/kkbox_models"))
    mlflow.set_tracking_uri(os.getenv(
        "MLFLOW_TRACKING_URI", f"sqlite:///{(model_dir / 'mlflow.db').resolve().as_posix()}"))
    client = MlflowClient()
    client.set_registered_model_alias("KKBoxChurn", "champion", previous)
    client.set_model_version_tag("KKBoxChurn", promotion["candidate_version"], "promotion", "rolled_back")
    still_failing = smoke_test(args.api_url, str(previous), admin_key, demo_key)
    print("ROLLED_BACK_TO", previous, "ok" if still_failing is None else f"but {still_failing}")
    sys.exit(1)


if __name__ == "__main__":
    main()
