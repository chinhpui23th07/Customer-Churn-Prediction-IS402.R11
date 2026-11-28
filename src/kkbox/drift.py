"""Compare cutoff-safe KKBox feature distributions across the two label periods."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb
import numpy as np
from scipy.stats import ks_2samp, wasserstein_distance

from src.kkbox.contract import FEATURE_COLUMNS, FEATURE_VERSION, period_roles


def _reference_bin_edges(reference: np.ndarray) -> np.ndarray:
    """Learn non-degenerate PSI bin edges even under >=90% zero/point-mass concentration."""
    unique, counts = np.unique(reference, return_counts=True)
    if len(unique) == 1:
        value = float(unique[0])
        return np.array([
            -np.inf,
            np.nextafter(value, -np.inf),
            np.nextafter(value, np.inf),
            np.inf,
        ])
    if len(unique) <= 10:
        return np.r_[-np.inf, (unique[:-1] + unique[1:]) / 2.0, np.inf]

    interior: list[float] = []
    zero_mask = reference == 0.0
    if np.mean(zero_mask) >= 0.05:
        interior.extend([
            float(np.nextafter(0.0, -np.inf)),
            float(np.nextafter(0.0, np.inf)),
        ])
        remainder = reference[~zero_mask]
    else:
        max_idx = int(np.argmax(counts))
        if counts[max_idx] / len(reference) >= 0.20:
            mode_val = float(unique[max_idx])
            interior.extend([
                float(np.nextafter(mode_val, -np.inf)),
                float(np.nextafter(mode_val, np.inf)),
            ])
            remainder = reference[reference != mode_val]
        else:
            remainder = reference

    if len(remainder) > 0:
        rem_unique = np.unique(remainder)
        if len(rem_unique) <= 8:
            interior.extend(((rem_unique[:-1] + rem_unique[1:]) / 2.0).tolist())
        else:
            quantiles = np.unique(np.quantile(remainder, np.linspace(0.0, 1.0, 10)))
            interior.extend(quantiles[1:-1].tolist())

    clean = np.unique(np.asarray([x for x in interior if np.isfinite(x)], dtype=float))
    if len(clean) == 0:
        mid = float(np.median(reference))
        clean = np.unique(np.array([np.nextafter(mid, -np.inf), np.nextafter(mid, np.inf)]))
    return np.r_[-np.inf, clean, np.inf]


def population_stability_index(reference: np.ndarray, current: np.ndarray) -> float | None:
    """PSI using bins learned only from the reference distribution."""
    reference = np.asarray(reference, dtype=float)
    current = np.asarray(current, dtype=float)
    reference = reference[np.isfinite(reference)]
    current = current[np.isfinite(current)]
    if not len(reference) or not len(current):
        return None
    edges = _reference_bin_edges(reference)
    ref_counts = np.histogram(reference, bins=edges)[0]
    cur_counts = np.histogram(current, bins=edges)[0]
    ref_share = np.maximum(ref_counts / len(reference), 1e-6)
    cur_share = np.maximum(cur_counts / len(current), 1e-6)
    return float(np.sum((cur_share - ref_share) * np.log(cur_share / ref_share)))


def normalized_wasserstein(reference: np.ndarray, current: np.ndarray) -> float | None:
    """Wasserstein-1 distance normalized by reference standard deviation."""
    if not len(reference) or not len(current):
        return None
    raw = float(wasserstein_distance(reference, current))
    if raw == 0.0:
        return 0.0
    scale = float(np.std(reference))
    if scale <= 1e-12:
        q75, q25 = np.percentile(reference, [75, 25])
        scale = float(q75 - q25)
    if scale <= 1e-12:
        return float(raw)
    return float(raw / scale)


def compare_feature(reference: np.ndarray, current: np.ndarray) -> dict:
    reference = np.asarray(reference, dtype=float)
    current = np.asarray(current, dtype=float)
    valid_ref = reference[np.isfinite(reference)]
    valid_cur = current[np.isfinite(current)]
    psi = population_stability_index(valid_ref, valid_cur)
    ks = ks_2samp(valid_ref, valid_cur, method="asymp") if len(valid_ref) and len(valid_cur) else None
    norm_w = normalized_wasserstein(valid_ref, valid_cur)
    ref_missing = 1.0 - (len(valid_ref) / len(reference)) if len(reference) else 1.0
    cur_missing = 1.0 - (len(valid_cur) / len(current)) if len(current) else 1.0
    ks_drift = bool(ks is not None and ks.statistic >= 0.1 and ks.pvalue < 0.01)
    wasserstein_drift = bool(norm_w is not None and norm_w >= 0.25)
    return {
        "reference_non_null": len(valid_ref),
        "current_non_null": len(valid_cur),
        "reference_missing_rate": round(ref_missing, 6),
        "current_missing_rate": round(cur_missing, 6),
        "missing_rate_delta": round(cur_missing - ref_missing, 6),
        "psi": round(psi, 6) if psi is not None else None,
        "ks_statistic": round(float(ks.statistic), 6) if ks is not None else None,
        "ks_p_value": float(ks.pvalue) if ks is not None else None,
        "normalized_wasserstein": round(norm_w, 6) if norm_w is not None else None,
        "drift_flag": bool(
            (psi is not None and psi >= 0.2)
            or abs(cur_missing - ref_missing) >= 0.05
            or ks_drift
            or wasserstein_drift
        ),
    }


def load_period(connection: duckdb.DuckDBPyConnection, pattern: str, period: str, cap: int):
    columns = ", ".join(FEATURE_COLUMNS)
    return connection.execute(
        f"SELECT {columns} FROM read_parquet(?, hive_partitioning=true) "
        "WHERE label_period = ? ORDER BY hash(snapshot_key) LIMIT ?",
        [pattern, period, cap],
    ).fetchdf()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, default=Path("data/kkbox_processed/features"))
    parser.add_argument("--audit", type=Path, default=Path("docs/experiments/kkbox_etl_audit.json"))
    parser.add_argument("--report", type=Path, default=Path("docs/experiments/kkbox_drift_report.json"))
    parser.add_argument("--sample-cap", type=int, default=100_000)
    parser.add_argument("--require-full", action="store_true")
    args = parser.parse_args()
    if args.sample_cap < 100:
        parser.error("--sample-cap must be at least 100")
    audit = json.loads(args.audit.read_text(encoding="utf-8"))
    if args.require_full and (audit["status"] != "full_cohort" or not audit["complete_source"]):
        parser.error("Full drift report requires a complete-source ETL audit")
    roles = period_roles()  # reference = period the model trained on, current = newest labelled period
    pattern = str(args.features / "**" / "*.parquet")
    connection = duckdb.connect()
    try:
        connection.execute("SET memory_limit='3GB'")
        reference = load_period(connection, pattern, roles["train"], args.sample_cap)
        current = load_period(connection, pattern, roles["test"], args.sample_cap)
    finally:
        connection.close()
    if len(reference) < 100 or len(current) < 100:
        raise RuntimeError("Need at least 100 snapshots in both periods")
    features = {
        name: compare_feature(reference[name].to_numpy(), current[name].to_numpy())
        for name in FEATURE_COLUMNS
    }
    report = {
        "analysis": "historical_feature_replay",
        "mode": "pilot" if audit["status"] == "pilot" else "full",
        "feature_version": FEATURE_VERSION,
        "source_revision_sha": audit["source_revision_sha"],
        "reference_period": roles["train"], "current_period": roles["test"],
        "reference_rows_sampled": len(reference), "current_rows_sampled": len(current),
        "sample_cap_per_period": args.sample_cap,
        "flag_rule": (
            "PSI >= 0.2 or |missing_delta| >= 0.05 or "
            "(KS >= 0.1 and ks_p_value < 0.01) or normalized_wasserstein >= 0.25"
        ),
        "flagged_features": [name for name, detail in features.items() if detail["drift_flag"]],
        "features": features,
        "warning": "Pilot source history is incomplete; this report is only a pipeline check."
        if audit["status"] == "pilot" else
        "Historical cohort comparison, not production or performance drift.",
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in (
        "mode", "reference_rows_sampled", "current_rows_sampled", "flagged_features")}, indent=2))


if __name__ == "__main__":
    main()
