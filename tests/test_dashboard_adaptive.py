"""Adaptive dashboard readiness and coverage tests."""

from datetime import datetime, timedelta, UTC

import pytest

from scripts import dashboard_adaptive as adaptive


NOW = datetime(2026, 12, 17, 1, 2, tzinfo=UTC)
EVALUATION_START = NOW - timedelta(hours=1, minutes=2)


@pytest.fixture
def observations(monkeypatch):
    records = {
        "system": [],
        "host_health": [],
    }

    def add(timestamp, cpu):
        common = {
            "snapshot_id": timestamp.isoformat(),
            "hostname": "test-host",
            "started_at_utc": timestamp.isoformat(),
            "collector_status": "collected",
        }

        records["system"].append({
            **common,
            "data": {
                "cpu_percent": cpu,
                "memory_percent": 20,
            },
        })

        records["host_health"].append({
            **common,
            "data": {
                "hardware": {
                    "temperature_c": 40,
                },
            },
        })

    start = EVALUATION_START - timedelta(hours=24)

    for hour in range(24):
        for minute in range(30):
            add(
                start + timedelta(
                    hours=hour,
                    minutes=minute,
                ),
                10,
            )

    add(EVALUATION_START, 10)
    add(EVALUATION_START + timedelta(minutes=1), 20)
    add(EVALUATION_START + timedelta(minutes=3), 25)

    monkeypatch.setattr(
        adaptive,
        "query_history",
        lambda collector, **kwargs: {
            "records": records[collector],
            "truncated": False,
        },
    )

    return records


def test_adaptive_ready_baseline(observations):
    report = adaptive.collect_adaptive(now=NOW)
    cpu = report["metrics"]["cpu_percent"]

    assert cpu["status"] == "ready"
    assert cpu["qualifying_hours"] == 24
    assert cpu["baseline"]["median"] == 10
    assert cpu["upper_threshold"] == 20
    assert cpu["anomaly_count"] == 2

    assert report["series"]["cpu_percent"]["values"][:4] == [
        10, 20, None, 25
    ]

    assert cpu["evaluation_status"] == "partial_coverage"

    page = adaptive.render_adaptive(report)

    assert page.count('class="anomaly-marker"') == 2
    assert 'class="reference-line"' in page
    assert "Partial coverage" in page


def test_adaptive_provisional_baseline(observations):
    for records in observations.values():
        del records[:30]

    report = adaptive.collect_adaptive(now=NOW)
    cpu = report["metrics"]["cpu_percent"]

    assert cpu["status"] == "provisional"
    assert cpu["qualifying_hours"] == 23
    assert cpu["upper_threshold"] is None
    assert cpu["anomaly_count"] is None

    page = adaptive.render_adaptive(report)

    assert "Not evaluated" in page
    assert "Baseline not ready" in page
    assert 'class="anomaly-marker"' not in page


def test_adaptive_no_evaluation_data(observations):
    for records in observations.values():
        del records[-3:]

    report = adaptive.collect_adaptive(now=NOW)
    cpu = report["metrics"]["cpu_percent"]

    assert cpu["status"] == "ready"
    assert cpu["evaluation_status"] == "no_valid_data"
    assert cpu["anomaly_count"] is None

    page = adaptive.render_adaptive(report)

    assert "No valid evaluation measurements" in page


def test_adaptive_duplicate_minute_rejected(observations):
    observations["system"].append(
        observations["system"][-1].copy()
    )

    with pytest.raises(RuntimeError, match="Duplicate"):
        adaptive.collect_adaptive(now=NOW)


def test_adaptive_truncated_history_rejected(monkeypatch):
    monkeypatch.setattr(
        adaptive,
        "query_history",
        lambda *args, **kwargs: {
            "records": [],
            "truncated": True,
        },
    )

    with pytest.raises(RuntimeError, match="Incomplete"):
        adaptive.collect_adaptive(now=NOW)
