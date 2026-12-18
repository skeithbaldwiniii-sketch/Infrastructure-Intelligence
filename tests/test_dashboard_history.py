"""Historical dashboard accuracy and coverage tests."""

from datetime import datetime, timedelta, UTC

import pytest

from scripts import dashboard_history as history


START = datetime(2026, 12, 16, tzinfo=UTC)
NOW = START + timedelta(hours=1, minutes=2)


def record(minute, data, status="collected"):
    return {
        "started_at_utc": (
            START + timedelta(minutes=minute)
        ).isoformat(),
        "collector_status": status,
        "data": data,
    }


@pytest.fixture
def observations(monkeypatch):
    records = {
        "system": [
            record(0, {
                "cpu_percent": 10,
                "memory_percent": 20,
            }),
            record(2, {
                "cpu_percent": 20,
                "memory_percent": 30,
            }),
            record(3, {
                "cpu_percent": 150,
                "memory_percent": 40,
            }),
        ],
        "host_health": [
            record(0, {"hardware": {"temperature_c": 40}}),
            record(2, {"hardware": {"temperature_c": 42}}),
        ],
    }

    monkeypatch.setattr(
        history,
        "query_history",
        lambda collector, **kwargs: {
            "records": records[collector],
            "truncated": False,
        },
    )

    return records


def test_history_preserves_missing_slots(observations):
    report = history.collect_history(now=NOW)

    cpu = report["series"]["cpu_percent"]

    assert len(cpu["values"]) == 60
    assert cpu["values"][:4] == [10, None, 20, None]
    assert cpu["valid_slots"] == 2
    assert cpu["observed_slots"] == 3
    assert cpu["minimum"] == 10
    assert cpu["maximum"] == 20
    assert cpu["mean"] == 15
    assert cpu["coverage_percent"] == pytest.approx(100 * 2 / 60)


def test_history_rejects_duplicate_minutes(observations):
    observations["system"].append(
        record(0, {"cpu_percent": 15})
    )

    with pytest.raises(RuntimeError, match="Duplicate"):
        history.collect_history(now=NOW)


def test_history_rejects_truncated_source(monkeypatch):
    monkeypatch.setattr(
        history,
        "query_history",
        lambda *args, **kwargs: {
            "records": [],
            "truncated": True,
        },
    )

    with pytest.raises(RuntimeError, match="Incomplete"):
        history.collect_history(now=NOW)


def test_history_rejects_invalid_range():
    with pytest.raises(ValueError, match="Unsupported"):
        history.collect_history(hours=1000, now=NOW)


def test_history_renders_disconnected_observations(observations):
    report = history.collect_history(now=NOW)

    chart = history.render_chart(
        report,
        ("cpu_percent",),
        unit="%",
    )

    assert chart.count("<circle") == 2
    assert "<polyline" not in chart

    page = history.render_history(report)

    assert "Historical resource analysis" in page
    assert "Descriptive statistics and coverage" in page
    assert "/history?hours=24" in page
