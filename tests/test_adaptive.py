"""Regression tests for adaptive anomaly shadow evaluation."""

from datetime import datetime, timedelta, UTC

import pytest

from analytics.adaptive import evaluate_metric


START = datetime(2026, 12, 16, tzinfo=UTC)
END = (START + timedelta(hours=3)).isoformat()


def record(minute, value):
    return {
        "snapshot_id": f"snapshot-{minute}",
        "hostname": "test-host",
        "started_at_utc": (
            START + timedelta(minutes=minute)
        ).isoformat(),
        "collector_status": "collected",
        "data": {"cpu_percent": value},
    }


def evaluate(records, **options):
    return evaluate_metric(
        records,
        metric="cpu_percent",
        end=END,
        **options,
    )


def training():
    return [
        record(0, 10),
        record(1, 10),
        record(60, 10),
        record(61, 10),
    ]


def test_adaptive_provisional():
    result = evaluate(training())

    assert result["status"] == "unavailable"
    assert result["upper_threshold"] is None
    assert result["anomaly_count"] is None

    result = evaluate(
        training(),
        min_samples=2,
    )

    assert result["status"] == "provisional"
    assert result["qualifying_hours"] == 2


def test_adaptive_zero_mad_floor():
    result = evaluate(
        training() + [record(120, 15)],
        min_hours=2,
        min_samples=2,
    )

    assert result["status"] == "ready"
    assert result["baseline"]["mad"] == 0
    assert result["upper_threshold"] == 20
    assert result["anomaly_count"] == 0


def test_adaptive_no_training_leakage():
    result = evaluate(
        training() + [record(120, 90)],
        min_hours=2,
        min_samples=2,
    )

    assert result["baseline"]["count"] == 4
    assert result["baseline"]["median"] == 10
    assert result["evaluation"]["maximum"] == 90
    assert result["anomaly_count"] == 1


def test_adaptive_excludes_sparse_training_hours():
    result = evaluate(
        [record(0, 95), record(60, 10), record(61, 10)],
        min_hours=1,
        min_samples=2,
    )

    assert result["qualifying_hours"] == 1
    assert result["baseline"]["count"] == 2
    assert result["baseline"]["median"] == 10


def test_adaptive_missing_measurement():
    result = evaluate(
        training() + [record(120, None)],
        min_hours=2,
        min_samples=2,
    )

    assert result["evaluation"]["missing"] == 1
    assert result["evaluation"]["count"] == 0
    assert result["anomaly_count"] is None
    assert result["evaluation_status"] == "no_valid_data"


def test_adaptive_threshold_boundary():
    result = evaluate(
        training() + [record(120, 20)],
        min_hours=2,
        min_samples=2,
    )

    assert result["anomaly_count"] == 1


def test_adaptive_rejects_future_observation():
    with pytest.raises(ValueError, match="outside"):
        evaluate(training() + [record(180, 20)])


def test_adaptive_rejects_unordered_observations():
    with pytest.raises(ValueError, match="chronological"):
        evaluate(list(reversed(training())))

def test_adaptive_complete_evaluation_coverage():
    result = evaluate(
        training() + [
            record(minute, 10)
            for minute in range(120, 180)
        ],
        min_hours=2,
        min_samples=2,
    )

    assert result["evaluation_status"] == "complete_coverage"
    assert result["anomaly_count"] == 0

    coverage = result["evaluation_coverage"]

    assert coverage["valid_minute_slots"] == 60
    assert coverage["missing_valid_minute_slots"] == 0
    assert coverage["valid_minute_coverage_percent"] == 100


def test_adaptive_empty_evaluation_window():
    result = evaluate(
        training(),
        min_hours=2,
        min_samples=2,
    )

    assert result["status"] == "ready"
    assert result["evaluation_status"] == "no_valid_data"
    assert result["anomaly_count"] is None


def test_adaptive_duplicate_minute_coverage():
    first = record(120, 10)
    second = record(120, 90)

    second["snapshot_id"] = "another-snapshot"
    second["started_at_utc"] = (
        datetime.fromisoformat(first["started_at_utc"])
        + timedelta(seconds=20)
    ).isoformat()

    result = evaluate(
        training() + [first, second],
        min_hours=2,
        min_samples=2,
    )

    assert result["evaluation_status"] == "partial_coverage"
    assert result["evaluation"]["count"] == 2
    assert result["anomaly_count"] == 1

    coverage = result["evaluation_coverage"]

    assert coverage["valid_minute_slots"] == 1
    assert coverage["missing_valid_minute_slots"] == 59
