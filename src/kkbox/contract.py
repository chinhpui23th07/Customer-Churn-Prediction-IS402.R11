"""Shared KKBox feature and cutoff contract for ETL, training and serving."""

import json
import os
from pathlib import Path

# A new labelled month is registered by adding one line to this file, never by editing code.
# It sits beside the code because the VM deploy ships only src/kkbox (the API needs the cutoffs too).
PERIODS_FILE = Path(__file__).with_name("periods.json")


def load_windows() -> dict:
    """Label period -> {source label split, feature cutoff}, read at call time so new periods need no code change."""
    path = Path(os.getenv("KKBOX_PERIODS_FILE", PERIODS_FILE))
    return json.loads(path.read_text(encoding="utf-8"))


def period_roles(windows: dict | None = None) -> dict:
    """Newest period is the time holdout; the one before it is trained on (hash train/validation split)."""
    ordered = sorted(windows if windows is not None else load_windows())
    if len(ordered) < 2:
        raise ValueError("Need at least two labelled periods: one to train on and a newer one to test on")
    # shortcut: trains on the previous period only; refit on all labelled periods once the gate has passed.
    return {"train": ordered[-2], "test": ordered[-1]}


WINDOWS = load_windows()
ALLOWED_CUTOFFS = {window["cutoff"] for window in WINDOWS.values()}
FEATURE_VERSION = "kkbox-v1"
FEATURE_COLUMNS = [
    "txn_count_30d", "paid_amount_30d", "cancel_count_90d",
    "days_since_last_txn", "last_auto_renew", "days_until_expiry",
    "active_days_30d", "listening_secs_30d", "days_since_last_listen",
    "registration_tenure_days", "has_txn_history", "has_listening_history",
]
