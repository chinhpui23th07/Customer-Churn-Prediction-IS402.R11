"""Strict Pydantic request/response schemas for the KKBox churn API."""

from __future__ import annotations

import math
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field, StrictStr, field_validator

from src.kkbox.contract import ALLOWED_CUTOFFS, FEATURE_COLUMNS

MAX_UINT64 = 2**64 - 1
MAX_FLOAT32 = float(np.finfo(np.float32).max)

INTEGER_FEATURES = frozenset({
    "txn_count_30d",
    "cancel_count_90d",
    "last_auto_renew",
    "active_days_30d",
    "has_txn_history",
    "has_listening_history",
})

BINARY_FEATURES = frozenset({
    "last_auto_renew",
    "has_txn_history",
    "has_listening_history",
})

FEATURE_BOUNDS: dict[str, tuple[float, float]] = {
    "txn_count_30d": (0.0, 1_000_000.0),
    "paid_amount_30d": (0.0, 1_000_000_000.0),
    "cancel_count_90d": (0.0, 1_000_000.0),
    "days_since_last_txn": (0.0, 36500.0),
    "last_auto_renew": (0.0, 1.0),
    "days_until_expiry": (-36500.0, 36500.0),
    "active_days_30d": (0.0, 30.0),
    "listening_secs_30d": (0.0, 2_592_000.0),
    "days_since_last_listen": (0.0, 36500.0),
    "registration_tenure_days": (0.0, 36500.0),
    "has_txn_history": (0.0, 1.0),
    "has_listening_history": (0.0, 1.0),
}


def _validate_feature_value(name: str, value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a JSON number or null")
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} exceeds finite float32 range") from exc
    if not math.isfinite(numeric) or abs(numeric) > MAX_FLOAT32:
        raise ValueError(f"{name} exceeds finite float32 range")
    if name in BINARY_FEATURES and numeric not in (0.0, 1.0):
        raise ValueError(f"{name} must be 0 or 1")
    if name in INTEGER_FEATURES and not numeric.is_integer():
        raise ValueError(f"{name} must be an integer")
    low, high = FEATURE_BOUNDS[name]
    if numeric < low or numeric > high:
        raise ValueError(f"{name} must be between {low:g} and {high:g}")
    return numeric


def _validate_cross_field_rules(values: dict[str, float | None]) -> None:
    if values["has_txn_history"] == 0.0:
        for col in ("txn_count_30d", "paid_amount_30d", "cancel_count_90d"):
            if values[col] is not None and values[col] > 0.0:
                raise ValueError(f"has_txn_history=0 contradicts positive {col}")
        for col in ("last_auto_renew", "days_since_last_txn", "days_until_expiry"):
            if values[col] is not None:
                raise ValueError(f"has_txn_history=0 contradicts non-null {col}")
    if values["has_listening_history"] == 0.0:
        for col in ("active_days_30d", "listening_secs_30d"):
            if values[col] is not None and values[col] > 0.0:
                raise ValueError(f"has_listening_history=0 contradicts positive {col}")
        if values["days_since_last_listen"] is not None:
            raise ValueError("has_listening_history=0 contradicts non-null days_since_last_listen")

    active_days = values["active_days_30d"]
    listen_secs = values["listening_secs_30d"]
    if active_days is not None and listen_secs is not None:
        if active_days == 0.0 and listen_secs > 0.0:
            raise ValueError("active_days_30d=0 contradicts positive listening_secs_30d")
        if active_days > 0.0 and listen_secs == 0.0:
            raise ValueError("positive active_days_30d contradicts listening_secs_30d=0")
        if listen_secs > active_days * 86_400.0:
            raise ValueError("listening_secs_30d cannot exceed active_days_30d * 86400")

    last_listen = values["days_since_last_listen"]
    if active_days is not None and last_listen is not None:
        if active_days > 0.0 and last_listen > 30.0 - active_days:
            raise ValueError(
                "days_since_last_listen exceeds 30-day window bound for active_days_30d"
            )
        if active_days == 0.0 and last_listen < 30.0:
            raise ValueError("active_days_30d=0 contradicts days_since_last_listen < 30")

    txn_count = values["txn_count_30d"]
    paid_amount = values["paid_amount_30d"]
    last_txn = values["days_since_last_txn"]
    if txn_count is not None and last_txn is not None:
        if txn_count > 0.0 and last_txn > 29.0:
            raise ValueError("txn_count_30d > 0 contradicts days_since_last_txn > 29")
        if txn_count == 0.0 and last_txn < 30.0:
            raise ValueError("txn_count_30d=0 contradicts days_since_last_txn < 30")
    if txn_count == 0.0 and paid_amount is not None and paid_amount > 0.0:
        raise ValueError("txn_count_30d=0 contradicts positive paid_amount_30d")
    cancel_count = values["cancel_count_90d"]
    if cancel_count is not None and cancel_count > 0.0 and last_txn is not None and last_txn > 89.0:
        raise ValueError("cancel_count_90d > 0 contradicts days_since_last_txn > 89")

    tenure = values["registration_tenure_days"]
    if tenure is not None:
        if last_listen is not None and last_listen > tenure:
            raise ValueError("days_since_last_listen cannot exceed registration_tenure_days")
        if last_txn is not None and last_txn > tenure:
            raise ValueError("days_since_last_txn cannot exceed registration_tenure_days")
        if active_days is not None and active_days > tenure + 1.0:
            raise ValueError("active_days_30d cannot exceed registration_tenure_days + 1")


class PredictionRequest(BaseModel):
    subscriber_key: StrictStr = Field(
        ..., description="Pseudonymized 64-bit key as a decimal string"
    )
    as_of_date: StrictStr = Field(
        ..., description="Supported feature cutoff date from contract.ALLOWED_CUTOFFS"
    )

    @field_validator("as_of_date")
    @classmethod
    def valid_cutoff(cls, value: str) -> str:
        if value not in ALLOWED_CUTOFFS:
            allowed = ", ".join(sorted(ALLOWED_CUTOFFS))
            raise ValueError(f"as_of_date must be one of: {allowed}")
        return value

    @field_validator("subscriber_key")
    @classmethod
    def valid_key(cls, value: str) -> str:
        if not value or len(value) > 20:
            raise ValueError("subscriber_key must be a 1-20 digit uint64 decimal string")
        if (
            not value.isascii()
            or not value.isdecimal()
            or (len(value) > 1 and value[0] == "0")
        ):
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
    features: dict[str, float | None]

    @field_validator("features", mode="before")
    @classmethod
    def valid_features(cls, raw: Any) -> dict[str, float | None]:
        if not isinstance(raw, dict):
            raise ValueError("features must be a JSON object")
        if set(raw.keys()) != set(FEATURE_COLUMNS):
            raise ValueError("features must contain exactly the 12 KKBox model columns")
        cleaned = {name: _validate_feature_value(name, raw[name]) for name in FEATURE_COLUMNS}
        if all(value is None for value in cleaned.values()):
            raise ValueError("at least one feature value is required")
        _validate_cross_field_rules(cleaned)
        return cleaned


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
