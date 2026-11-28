"""Verify KKBox feature cutoffs with events on both sides of the boundary."""

from datetime import date
from pathlib import Path

import pytest

from src.kkbox.features import FEATURE_COLUMNS, build_snapshot


@pytest.fixture(scope="module")
def spark():
    pyspark_sql = pytest.importorskip("pyspark.sql")
    session = (pyspark_sql.SparkSession.builder.master("local[1]").appName("kkbox-feature-tests")
               .config("spark.ui.enabled", "false")
               .config("spark.sql.shuffle.partitions", "2")
               .getOrCreate())
    yield session
    session.stop()


def test_build_snapshot_validates_inputs_without_spark():
    with pytest.raises(ValueError, match="Unknown label period"):
        build_snapshot(None, None, None, None, "2026-01")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="sample_modulus"):
        build_snapshot(None, None, None, None, "2017-02", sample_modulus=0)  # type: ignore[arg-type]


def test_features_filters_non_positive_daily_secs():
    import ast

    src = (Path(__file__).resolve().parents[1] / "src" / "kkbox" / "features.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    assign_lines = {}
    daily_segment = ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            assign_lines[name] = node.lineno
            if name == "listening_daily":
                daily_segment = ast.get_source_segment(src, node) or ""
    assert '.where(F.col("daily_secs") > 0.0)' in daily_segment
    assert assign_lines["listening_daily"] < assign_lines["listening_agg"]


def frame(spark, fields, rows):
    from pyspark.sql.types import StructField, StructType

    return spark.createDataFrame(rows, StructType([StructField(*field) for field in fields]))


def test_cutoff_excludes_future_events_and_preserves_window_key(spark):
    from pyspark.sql.types import DateType, DoubleType, IntegerType, LongType, StringType

    labels = frame(spark, [
        ("subscriber_key", LongType(), False), ("label_window", StringType(), False),
        ("is_churn", IntegerType(), False),
    ], [(1, "train", 1), (2, "train", 0), (3, "train", 0), (1, "train_v2", 0)])
    members = frame(spark, [
        ("subscriber_key", LongType(), False), ("registration_month", DateType(), True),
    ], [(1, date(2016, 1, 1)), (1, date(2016, 1, 1)), (2, None), (3, date(2016, 6, 1))])
    transactions = frame(spark, [
        ("subscriber_key", LongType(), False), ("event_key", LongType(), False),
        ("transaction_date", DateType(), False), ("membership_expire_date", DateType(), False),
        ("actual_amount_paid", IntegerType(), False), ("is_auto_renew", IntegerType(), False),
        ("is_cancel", IntegerType(), False),
    ], [
        (1, 1, date(2017, 1, 15), date(2017, 2, 15), 10, 1, 0),
        (1, 2, date(2017, 2, 2), date(2017, 3, 2), 100, 0, 0),
        (1, 3, date(2017, 2, 28), date(2017, 2, 28), 0, 0, 1),
        (2, 4, date(2017, 1, 30), date(1970, 1, 1), 20, 1, 0),
    ])
    listening = frame(spark, [
        ("subscriber_key", LongType(), False), ("activity_date", DateType(), False),
        ("total_secs", DoubleType(), False),
    ], [
        (1, date(2017, 1, 31), 30.0),
        (1, date(2017, 1, 20), 0.0),
        (1, date(2017, 2, 1), 300.0),
        (2, date(2017, 1, 30), 100_000.0),
        (3, date(2017, 1, 25), -50.0),
        (3, date(2017, 1, 26), 0.0),
    ])

    feb = {row["subscriber_key"]: row.asDict() for row in
           build_snapshot(labels, members, transactions, listening, "2017-02").collect()}
    mar = {row["subscriber_key"]: row.asDict() for row in
           build_snapshot(labels, members, transactions, listening, "2017-03").collect()}

    assert set(feb) == {"1", "2", "3"}
    assert feb["1"]["snapshot_key"] == "1|2017-01-31"
    assert feb["1"]["txn_count_30d"] == 1
    assert feb["1"]["paid_amount_30d"] == 10.0
    assert feb["1"]["active_days_30d"] == 1
    assert feb["1"]["listening_secs_30d"] == 30.0
    assert feb["1"]["last_auto_renew"] == 1
    assert feb["1"]["days_until_expiry"] == 15
    assert feb["1"]["is_churn"] == 1
    assert feb["2"]["days_until_expiry"] is None
    assert feb["2"]["listening_secs_30d"] == 86400.0
    assert feb["3"]["active_days_30d"] == 0
    assert feb["3"]["listening_secs_30d"] == 0.0
    assert feb["3"]["has_listening_history"] == 0
    assert feb["3"]["days_since_last_listen"] is None
    assert mar["1"]["snapshot_key"] == "1|2017-02-28"
    assert mar["1"]["txn_count_30d"] == 2
    assert mar["1"]["cancel_count_90d"] == 1
    assert mar["1"]["active_days_30d"] == 2
    assert mar["1"]["is_churn"] == 0
    assert set(FEATURE_COLUMNS).issubset(feb["1"])
