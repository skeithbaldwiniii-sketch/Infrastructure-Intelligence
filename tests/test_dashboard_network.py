"""Historical network dashboard regression tests."""

from datetime import datetime, timedelta, UTC

import pytest

from scripts import dashboard_network as network
from scripts.dashboard_history import render_chart


START = datetime(2026, 12, 16, tzinfo=UTC)
NOW = START + timedelta(hours=1, minutes=2)


def record(minute, data):
    return {
        "started_at_utc": (
            START + timedelta(minutes=minute)
        ).isoformat(),
        "collector_status": "collected",
        "data": data,
    }


@pytest.fixture
def observations(monkeypatch):
    records = [
        record(0, {
            "local_dns": {
                "status": "ok",
                "query_time_ms": 0,
            },
        }),
        record(1, {
            "local_dns": {
                "status": "failed",
                "query_time_ms": 0,
            },
        }),
        record(3, {
            "local_dns": {
                "status": "ok",
                "query_time_ms": 120,
            },
        }),
        record(4, {
            "local_dns": {
                "status": "ok",
                "query_time_ms": -5,
            },
        }),
    ]

    monkeypatch.setattr(
        network,
        "query_history",
        lambda *args, **kwargs: {
            "records": records,
            "truncated": False,
        },
    )

    return records


def test_network_preserves_failure_and_missing_slots(observations):
    report = network.collect_network(now=NOW)
    dns = report["series"]["local_dns"]

    assert dns["values"][:5] == [
        0, None, None, 120, None
    ]

    assert dns["outcomes"][:5] == [
        "success", "failed", "missing",
        "success", "success",
    ]

    assert dns["counts"]["success"] == 3
    assert dns["counts"]["failed"] == 1
    assert dns["counts"]["missing"] == 56
    assert dns["success_rate_percent"] == 75
    assert dns["valid_slots"] == 2

    assert dns["coverage_percent"] == pytest.approx(
        100 * 2 / 60
    )

    assert dns["slow_observations"] == 1
    assert dns["statistics"]["maximum"] == 120


def test_network_unavailable_probe(observations):
    report = network.collect_network(now=NOW)
    probe = report["series"]["external_ipv6"]

    assert probe["valid_slots"] == 0
    assert probe["counts"]["unknown"] == 4
    assert probe["success_rate_percent"] is None


def test_network_duplicate_minute_rejected(observations):
    observations.append(record(0, {}))

    with pytest.raises(RuntimeError, match="Duplicate"):
        network.collect_network(now=NOW)


def test_network_truncated_history_rejected(monkeypatch):
    monkeypatch.setattr(
        network,
        "query_history",
        lambda *args, **kwargs: {
            "records": [],
            "truncated": True,
        },
    )

    with pytest.raises(RuntimeError, match="Incomplete"):
        network.collect_network(now=NOW)


def test_network_rendering_preserves_gaps(observations):
    report = network.collect_network(now=NOW)

    chart = render_chart(
        report,
        ("local_dns",),
        unit=" ms",
        colors=network.COLORS,
    )

    assert chart.count("<circle") == 2
    assert "<polyline" not in chart

    page = network.render_network(report)

    assert "Historical network analysis" in page
    assert "Latency coverage" in page
    assert "/network?hours=24" in page
