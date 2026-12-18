"""Regression tests for mergeable DNS statistics."""

import statistics

from datetime import datetime, UTC

import pytest

from analytics import dns_aggregation as dns


def row(
    status="ok",
    latency=10,
    stale=False,
    code="NOERROR",
):
    probe = {
        "status": status,
        "query_time_ms": latency,
        "stale_answer": stale,
        "response_code": code,
    }

    return {
        "collector_status": "collected",
        "data": {
            "local_dns": dict(probe),
            "external_dns": dict(probe),
        },
    }


def test_dns_aggregation_mixed_outcomes():
    report = dns.summarize_probe([
        row(latency=10),
        row(status="failed", latency=500, code="SERVFAIL"),
        row(status="unknown", latency=None, code=None),
        {"collector_status": "failed", "data": None},
    ], "local_dns")

    assert report["observations"] == 4

    assert report["outcomes"] == {
        "ok": 1,
        "failed": 1,
        "unknown": 1,
        "collector_failed": 1,
    }

    assert report["success_rate_percent"] == 50
    assert report["known_outcome_coverage_percent"] == 50
    assert report["latency_ms"]["mean"] == 10
    assert report["latency_ms"]["count"] == 1

    assert report["response_codes"] == {
        "NOERROR": 1,
        "SERVFAIL": 1,
    }


def test_dns_aggregation_weighted_rollup():
    first = dns.summarize_dns_records([
        row(latency=10),
    ])

    second = dns.summarize_dns_records([
        row(latency=20),
        row(latency=30),
        row(latency=40),
    ])

    report = dns.rollup_dns([first, second])

    probe = report["probes"]["local_dns"]

    assert report["snapshots"] == 4
    assert probe["latency_ms"]["count"] == 4
    assert probe["latency_ms"]["mean"] == 25

    assert probe["latency_ms"][
        "population_variance"
    ] == pytest.approx(
        statistics.pvariance([10, 20, 30, 40])
    )


def test_dns_aggregation_stale_signals():
    report = dns.summarize_probe([
        row(stale=True),
        row(stale=False),
        row(stale=None),
        row(status="failed", stale=True),
    ], "local_dns")

    assert report["stale_signals"] == {
        "true": 1,
        "false": 1,
        "unknown": 1,
    }

    assert report["stale_signal_rate_percent"] == 50

    assert report["success_rate_percent"] == 75


def test_dns_aggregation_missing_latency():
    report = dns.summarize_probe([
        row(latency=None),
        row(latency=0),
    ], "local_dns")

    assert report["latency_ms"]["count"] == 1
    assert report["latency_ms"]["missing"] == 1
    assert report["latency_ms"]["mean"] == 0


def test_dns_aggregation_empty_hours():
    report = dns.rollup_dns([
        dns.summarize_dns_records([]),
        dns.summarize_dns_records([]),
    ])

    assert report["snapshots"] == 0
    assert report["hours_without_snapshots"] == 2

    probe = report["probes"]["local_dns"]

    assert probe["success_rate_percent"] is None
    assert probe["stale_signal_rate_percent"] is None
    assert probe["latency_ms"]["mean"] is None


def test_dns_aggregation_excludes_open_hour(monkeypatch):
    def hourly(**options):
        assert options["start"] == "2026-12-16T00:00:00+00:00"
        assert options["end"] == "2026-12-16T01:00:00+00:00"

        return {
            "hostname": "test-host",
            "buckets": [
                dns.summarize_dns_records([row()])
            ],
        }

    monkeypatch.setattr(
        dns, "summarize_hourly_dns", hourly
    )

    report = dns.summarize_daily_dns(
        day="2026-12-16",
        now=datetime(2026, 12, 16, 1, 30, tzinfo=UTC),
    )

    assert report["calendar_day_closed"] is False
    assert report["hours_included"] == 1
    assert report["hours_not_yet_included"] == 23
